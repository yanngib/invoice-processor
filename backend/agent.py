"""Orchestrator: extract images -> identify invoices -> extract -> validate <-> recover.

Plain Python control flow. The model only ever chooses among allowlisted recovery actions
with bounded parameters; it cannot trigger network access or anything outside this module."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import Settings
from .schemas import (
    Customer,
    Evidence,
    ExtractedInvoice,
    FileResult,
    IdentifyResult,
    Invoice,
    InvoiceValidation,
    Issue,
    LineItem,
    RecoveryDecision,
    Supplier,
    TaxLine,
)
from .tools import image as imgtools
from .tools.extraction import ProviderError, VisionProvider
from .tools.image import ImageRef, ModelImage
from .tools.pdf import extract_images
from .tools.validation import Context, is_unusable, issue_score, normalize_date, normalize_decimal, recoverable, validate_invoice

log = logging.getLogger(__name__)

Emit = Callable[..., None]  # emit(stage, severity, message, **extra)

SCALAR_FIELDS = [
    "invoice_number", "invoice_date", "due_date", "currency", "subtotal", "discount",
    "shipping", "fees", "tax", "total", "prices_include_tax", "line_items_complete", "document_type",
]
PARTY_FIELDS = [f"{p}.{k}" for p in ("supplier", "customer") for k in ("name", "address", "tax_id")]
LIST_FIELDS = ["line_items", "tax_breakdown"]
ALLOWED_FIELDS = set(SCALAR_FIELDS) | set(PARTY_FIELDS) | set(LIST_FIELDS) | {"supplier", "customer"}
DECIMAL_FIELDS = ["subtotal", "discount", "shipping", "fees", "tax", "total"]


def field_root(path: str) -> str | None:
    """Map an issue/evidence path (e.g. ``line_items[2].amount``) onto a mergeable field."""
    base = path.split("[")[0]
    if base in LIST_FIELDS or base in SCALAR_FIELDS or base in PARTY_FIELDS:
        return base
    head = base.split(".")[0]
    return head if head in ("supplier", "customer", *LIST_FIELDS) else None


def expand(fields: list[str]) -> list[str]:
    out: list[str] = []
    for f in fields:
        root = field_root(f)
        if root in ("supplier", "customer"):
            out += [p for p in PARTY_FIELDS if p.startswith(root + ".")]
        elif root:
            out.append(root)
        if root in ("subtotal", "total", "tax"):  # totals are read as one block
            out += ["subtotal", "discount", "shipping", "fees", "tax", "total"]
    return list(dict.fromkeys(out))


def _get(ext: ExtractedInvoice, path: str):
    obj = ext
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


def _set(data: dict, path: str, value) -> None:
    parts = path.split(".")
    for p in parts[:-1]:
        data = data[p]
    data[parts[-1]] = value


def has_evidence(ext: ExtractedInvoice, path: str) -> bool:
    for ev in ext.evidence:
        if ev.observed_text and (ev.field == path or ev.field.startswith(path + ".") or ev.field.startswith(path + "[")):
            return True
    return False


def merge(current: ExtractedInvoice, new: ExtractedInvoice, fields: list[str]) -> tuple[ExtractedInvoice, list[str]]:
    """Accept new values for ``fields`` only when the new reading cites source evidence.
    Returns the merged extraction and the list of fields that changed."""
    data = current.model_dump()
    evidence = [e for e in current.evidence]
    changed: list[str] = []
    for f in fields:
        new_val, old_val = _get(new, f), _get(current, f)
        if f in ("prices_include_tax", "line_items_complete", "document_type"):
            if new_val is not None and new_val != old_val:
                _set(data, f, new_val)
                changed.append(f)
            continue
        if new_val in (None, []) or not has_evidence(new, f):
            continue  # no evidence: keep the original value (or null)
        if new_val != old_val:
            _set(data, f, new.model_dump()[f] if "." not in f else new_val)
            changed.append(f)
            evidence = [e for e in evidence if not (e.field == f or e.field.startswith(f + ".") or e.field.startswith(f + "["))]
            evidence += [e for e in new.evidence if e.field == f or e.field.startswith(f + ".") or e.field.startswith(f + "[")]
    data["evidence"] = [e.model_dump() for e in evidence]
    if "line_items" in changed and new.line_items_complete is not None:
        data["line_items_complete"] = new.line_items_complete
    data["unreadable_fields"] = sorted(set(current.unreadable_fields) - set(changed) | (set(new.unreadable_fields) & set(fields)))
    return ExtractedInvoice.model_validate(data), changed


@dataclass
class Converted:
    invoice: Invoice
    ctx: Context


def to_invoice(ext: ExtractedInvoice, pages: list[int], page_of: dict[str, int], evidence_attempts: dict[str, int]) -> Converted:
    """Normalise model output into the output contract; malformed values become null + issue."""
    extra: list[Issue] = []

    def dec(value, path):
        v, ok = normalize_decimal(value)
        if not ok:
            extra.append(Issue(code="INVALID_NUMBER", field=path, severity="warning",
                               message=f"{path} could not be read as a number", observed=str(value)[:40]))
        return v

    def dt(value, path):
        v, ok = normalize_date(value)
        if not ok:
            extra.append(Issue(code="INVALID_DATE", field=path, severity="warning",
                               message=f"{path} is not an unambiguous ISO date", observed=str(value)[:40]))
        return v

    lines = [
        LineItem(
            description=(li.description or None),
            quantity=dec(li.quantity, f"line_items[{i}].quantity"),
            unit_price=dec(li.unit_price, f"line_items[{i}].unit_price"),
            amount=dec(li.amount, f"line_items[{i}].amount"),
        )
        for i, li in enumerate(ext.line_items)
    ]
    taxes = [
        TaxLine(rate=dec((t.rate or "").replace("%", "") or None, f"tax_breakdown[{i}].rate"),
                base=dec(t.base, f"tax_breakdown[{i}].base"), amount=dec(t.amount, f"tax_breakdown[{i}].amount"))
        for i, t in enumerate(ext.tax_breakdown)
    ]
    currency = ext.currency.strip().upper() if ext.currency and ext.currency.strip() else None
    evidence = [
        Evidence(field=e.field, page=page_of.get(e.image_id), image_id=e.image_id,
                 observed_text=e.observed_text, attempt=evidence_attempts.get(e.field, 0))
        for e in ext.evidence
    ]
    inv = Invoice(
        source_pages=pages,
        invoice_number=ext.invoice_number or None,
        invoice_date=dt(ext.invoice_date, "invoice_date"),
        due_date=dt(ext.due_date, "due_date"),
        supplier=Supplier(name=ext.supplier.name or None, address=ext.supplier.address or None, tax_id=ext.supplier.tax_id or None),
        customer=Customer(name=ext.customer.name or None, address=ext.customer.address or None),
        currency=currency,
        line_items=lines,
        subtotal=dec(ext.subtotal, "subtotal"),
        discount=dec(ext.discount, "discount"),
        shipping=dec(ext.shipping, "shipping"),
        fees=dec(ext.fees, "fees"),
        tax=dec(ext.tax, "tax"),
        tax_breakdown=taxes,
        total=dec(ext.total, "total"),
        evidence=evidence,
        validation=InvoiceValidation(status="needs_review"),
    )
    ctx = Context(
        document_type=ext.document_type,
        prices_include_tax=ext.prices_include_tax,
        line_items_complete=ext.line_items_complete,
        unreadable_fields=list(ext.unreadable_fields),
        extra_issues=extra,
    )
    return Converted(inv, ctx)


@dataclass
class GroupState:
    group_id: str
    refs: list[ImageRef]  # current views (may be derived), in reading order
    pages: list[int]
    extra_issues: list[Issue] = field(default_factory=list)


class Agent:
    def __init__(self, provider: VisionProvider, settings: Settings, emit: Emit):
        self.provider = provider
        self.settings = settings
        self.emit = emit

    # ------------------------------------------------------------------ helpers

    def _model_images(self, refs: list[ImageRef]) -> list[ModelImage]:
        out = []
        for r in refs:
            label_id = r.image_id
            desc = f"image_id={label_id} (page {r.page}"
            if r.transform:
                desc += f", derived: {r.transform['op']}"
            im = imgtools.for_model(r)
            out.append(ModelImage(**{**im.__dict__, "label": desc + f", {im.width}x{im.height}px)"}))
        return out

    # ------------------------------------------------------------------ main entry

    def run(self, pdf_path: Path, source_file: str, workdir: Path) -> FileResult:
        s = self.settings
        self.emit("extracting_images", "info", "Extracting embedded images")
        ex = extract_images(pdf_path, workdir, s.max_image_pixels)
        file_issues: list[Issue] = [Issue(code="BLANK_PAGE", severity="info", message=w) for w in ex.warnings]
        renders = [i for i in ex.images if i.source == "page_render"]
        self.emit(
            "extracting_images", "info",
            f"{len(ex.images)} image(s) on {ex.page_count} page(s); {len(renders)} page render(s); "
            f"{len(ex.skipped)} decorative image(s) ignored",
            images=[i.meta() for i in ex.images],
        )
        for r in renders:
            self.emit("extracting_images", "info", f"Page {r.page} rendered instead of extracted ({r.render_reason})")
        if not ex.images:
            file_issues.append(Issue(code="NO_IMAGES", severity="error", message="No readable content was found in the PDF"))
            return self._file_result(source_file, ex.page_count, [], file_issues)

        views: dict[str, ImageRef] = {}
        for ref in ex.images:
            v = imgtools.upright(ref, workdir)
            v.image_id = ref.image_id  # keep the stable id for the model; transform metadata records the change
            views[ref.image_id] = v

        # Identify ----------------------------------------------------------------------
        self.emit("identifying_invoices", "info", "Identifying invoices")
        ident = self._identify(list(views.values()))
        groups, cov_issues = self._groups(ident, views, ex.page_count, workdir)
        file_issues += cov_issues
        for i in cov_issues:
            self.emit("identifying_invoices", "warning", i.message)
        self.emit("identifying_invoices", "info", f"Identified {len(groups)} invoice(s)")
        if not groups:
            file_issues.append(Issue(code="NO_INVOICES_FOUND", severity="error",
                                     message="No invoice was identified in this file"))

        invoices: list[Invoice] = []
        for g in groups:
            invoices.append(self._process_group(g, workdir))
        return self._file_result(source_file, ex.page_count, invoices, file_issues)

    def _file_result(self, source_file, page_count, invoices, issues) -> FileResult:
        statuses = [inv.validation.status for inv in invoices]
        if not invoices or (statuses and all(st == "failed" for st in statuses)):
            status = "failed"
        elif any(st != "valid" for st in statuses) or any(i.severity in ("error", "warning") for i in issues):
            status = "needs_review"
        else:
            status = "valid"
        return FileResult(source_file=source_file, page_count=page_count, status=status,
                          invoice_count=len(invoices), invoices=invoices, issues=issues)

    def _identify(self, refs: list[ImageRef]) -> IdentifyResult:
        n = self.settings.max_images_per_request
        if len(refs) <= n:
            return self.provider.identify(self._model_images(refs))
        merged = IdentifyResult(images=[], invoices=[], warnings=[])
        for k in range(0, len(refs), n):
            part = self.provider.identify(self._model_images(refs[k:k + n]))
            merged.images += part.images
            for g in part.invoices:
                g.group_id = f"b{k // n + 1}-{g.group_id}"
                merged.invoices.append(g)
            merged.warnings += part.warnings
        merged.warnings.append("Images were identified in batches; invoices spanning batch boundaries may be split.")
        return merged

    def _groups(self, ident: IdentifyResult, views: dict[str, ImageRef], page_count: int, workdir: Path):
        issues: list[Issue] = []
        kinds = {c.image_id: c for c in ident.images if c.image_id in views}
        # Apply rotation the model reported, on a derived copy.
        for iid, c in kinds.items():
            if c.rotation_needed:
                v = views[iid]
                rotated = imgtools.derive(v, imgtools.rotate(imgtools.load(v.path), c.rotation_needed), workdir, "rotate", {"degrees": c.rotation_needed})
                rotated.image_id = iid
                views[iid] = rotated
                self.emit("identifying_invoices", "info", f"Rotated {iid} by {c.rotation_needed}°")

        groups: list[GroupState] = []
        used: set[str] = set()
        for g in ident.invoices:
            refs: list[ImageRef] = []
            for region in g.regions:
                v = views.get(region.image_id)
                if v is None:
                    issues.append(Issue(code="UNKNOWN_IMAGE", severity="warning",
                                        message=f"Model referred to an unknown image ({region.image_id[:20]})"))
                    continue
                used.add(region.image_id)
                if region.bbox_px:
                    scale = imgtools.for_model(v).scale
                    box = imgtools.clamp_box([round(c * scale) for c in region.bbox_px], v.width, v.height)
                    if box:
                        crop = imgtools.derive(v, imgtools.crop(imgtools.load(v.path), box), workdir, "crop", {"box_px": box, "purpose": "invoice_region"})
                        crop.image_id = f"{region.image_id}-{g.group_id}"
                        refs.append(crop)
                        continue
                refs.append(v)
            if not refs:
                continue
            gs = GroupState(group_id=g.group_id, refs=refs, pages=sorted({r.page for r in refs}))
            if g.ambiguous:
                gs.extra_issues.append(Issue(code="AMBIGUOUS_GROUPING", field="source_pages", severity="warning",
                                             message=f"Invoice boundaries are uncertain: {(g.ambiguity_reason or 'unspecified')[:200]}"))
            groups.append(gs)

        for w in ident.warnings:
            issues.append(Issue(code="IDENTIFICATION_WARNING", severity="warning", message=w[:300]))
        pages_seen = {views[i].page for i in used}
        for iid, v in views.items():
            kind = kinds.get(iid)
            if kind and kind.kind == "unreadable":
                issues.append(Issue(code="UNREADABLE_PAGE", field=None, severity="warning",
                                    message=f"Page {v.page} ({iid}) is unreadable"))
            elif kind and kind.kind in ("invoice", "invoice_continuation") and iid not in used:
                issues.append(Issue(code="UNGROUPED_INVOICE_IMAGE", severity="warning",
                                    message=f"{iid} looks like part of an invoice but was not assigned to one"))
            elif kind is None:
                issues.append(Issue(code="UNCLASSIFIED_IMAGE", severity="warning",
                                    message=f"{iid} was not classified"))
        accounted = pages_seen | {views[i].page for i, k in kinds.items() if k.kind in ("non_invoice", "unreadable")}
        for p in range(1, page_count + 1):
            if p not in accounted and any(v.page == p for v in views.values()):
                issues.append(Issue(code="PAGE_UNACCOUNTED", severity="warning",
                                    message=f"Page {p} is not part of any invoice and was not classified as non-invoice"))
        return groups, issues

    # ------------------------------------------------------------------ per invoice

    def _process_group(self, g: GroupState, workdir: Path) -> Invoice:
        s = self.settings
        gid = g.group_id
        page_of = {r.image_id: r.page for r in g.refs}
        try:
            self.emit("extracting", "info", f"{gid}: extracting fields from {len(g.refs)} image(s)", invoice=gid)
            current = self.provider.extract(self._model_images(g.refs))
        except ProviderError as exc:
            self.emit("extracting", "error", f"{gid}: extraction failed — {exc}", invoice=gid)
            return self._failed(g, str(exc))
        except Exception:
            log.exception("extraction failed")
            self.emit("extracting", "error", f"{gid}: extraction failed", invoice=gid)
            return self._failed(g, "Extraction failed unexpectedly")

        attempts_by_field: dict[str, int] = {}
        conv, status, issues, checks = self._validate(current, g, page_of, attempts_by_field)
        history: list[dict] = []
        attempt = 0
        stalled = 0
        while status != "failed" and recoverable(issues) and attempt < s.max_recovery_attempts:
            attempt += 1
            todo = recoverable(issues)
            try:
                self.emit("recovering", "warning", f"{gid}: {len(todo)} issue(s) to resolve ({', '.join(sorted({i.code for i in todo}))})", invoice=gid, attempt=attempt)
                decision = self.provider.decide(
                    self._model_images(g.refs),
                    self._affected_values(current, todo),
                    [i.model_dump(exclude_none=True) for i in todo],
                    history,
                )
                prev_refs = list(g.refs)
                outcome = self._apply(decision, g, current, todo, workdir, attempt, gid)
            except ProviderError as exc:
                self.emit("recovering", "error", f"{gid}: recovery attempt {attempt} failed — {exc}", invoice=gid, attempt=attempt)
                history.append({"attempt": attempt, "action": "error", "outcome": "provider error"})
                break
            except Exception:
                log.exception("recovery failed")
                self.emit("recovering", "error", f"{gid}: recovery attempt {attempt} failed unexpectedly", invoice=gid, attempt=attempt)
                break
            if outcome is None:  # stop
                history.append({"attempt": attempt, "action": "stop"})
                self.emit("recovering", "info", f"{gid}: agent chose to stop — {decision.reason[:200]}", invoice=gid, attempt=attempt)
                attempt -= 1  # a stop decision is not a recovery attempt
                break
            candidate, changed, params = outcome
            for f in changed:
                attempts_by_field[f] = attempt
            c_conv, c_status, c_issues, c_checks = self._validate(candidate, g, page_of, attempts_by_field)
            improved = issue_score(c_issues) < issue_score(issues)
            entry = {"attempt": attempt, "action": decision.action, "params": params, "changed": changed}
            if changed and (improved or issue_score(c_issues) == issue_score(issues)):
                current, conv, status, issues, checks = candidate, c_conv, c_status, c_issues, c_checks
                entry["outcome"] = "improved" if improved else "changed, no improvement"
            else:
                for f in changed:
                    attempts_by_field.pop(f, None)
                g.refs = prev_refs  # undo a rotation that did not help
                entry["outcome"] = "no supported change" if not changed else "rejected: made validation worse"
            history.append(entry)
            self.emit("validating", "info" if improved else "warning",
                      f"{gid}: attempt {attempt} ({decision.action}) — {entry['outcome']}", invoice=gid, attempt=attempt)
            stalled = 0 if improved else stalled + 1
            if stalled >= 2:
                self.emit("recovering", "warning", f"{gid}: stopping, no progress in two attempts", invoice=gid)
                break

        inv = conv.invoice
        inv.validation = InvoiceValidation(status=status, issues=issues, recovery_attempts=attempt, checks=checks)
        sev = "info" if status == "valid" else "warning" if status == "needs_review" else "error"
        self.emit("validating", sev, f"{gid}: {status.replace('_', ' ')} ({len(issues)} issue(s), {attempt} recovery attempt(s))", invoice=gid)
        return inv

    def _validate(self, ext: ExtractedInvoice, g: GroupState, page_of, attempts):
        conv = to_invoice(ext, g.pages, page_of, attempts)
        conv.ctx.extra_issues += g.extra_issues
        status, issues, checks = validate_invoice(conv.invoice, conv.ctx, self.settings.rounding_tolerance_units)
        return conv, status, issues, checks

    def _failed(self, g: GroupState, reason: str) -> Invoice:
        return Invoice(
            source_pages=g.pages,
            validation=InvoiceValidation(
                status="failed",
                issues=[Issue(code="EXTRACTION_FAILED", severity="error", message=reason), *g.extra_issues],
            ),
        )

    @staticmethod
    def _affected_values(ext: ExtractedInvoice, issues: list[Issue]) -> dict:
        fields = expand([i.field for i in issues if i.field])
        out = {}
        for f in fields:
            try:
                v = _get(ext, f)
            except AttributeError:
                continue
            out[f] = [x.model_dump() for x in v] if isinstance(v, list) else v
        return out

    def _apply(self, d: RecoveryDecision, g: GroupState, current: ExtractedInvoice, issues: list[Issue],
               workdir: Path, attempt: int, gid: str):
        """Execute one allowlisted action with bounded parameters. None means stop."""
        if d.action == "stop":
            return None
        fields = expand([f for f in d.fields if field_root(f)]) or expand([i.field for i in issues if i.field])
        fields = [f for f in fields if f in ALLOWED_FIELDS]
        by_id = {r.image_id: r for r in g.refs}
        target = by_id.get(d.image_id or "") or g.refs[0]
        params: dict = {"fields": fields}
        images = list(g.refs)
        msg = {
            "focused_extraction": "Re-reading affected fields",
            "inspect_line_items": "Re-reading line items",
            "inspect_totals": "Retrying totals region",
            "alternate_prompt": "Trying an alternate reading strategy",
        }.get(d.action)

        if d.action == "rotate":
            deg = d.rotate_degrees if d.rotate_degrees in (90, 180, 270) else None
            if deg is None:
                return current, [], {"error": "invalid rotation"}
            rotated = imgtools.derive(target, imgtools.rotate(imgtools.load(target.path), deg), workdir, "rotate", {"degrees": deg})
            rotated.image_id = target.image_id
            g.refs = [rotated if r is target else r for r in g.refs]
            images, params = g.refs, {"image_id": target.image_id, "degrees": deg}
            fields = sorted(ALLOWED_FIELDS - {"supplier", "customer"})
            msg = f"Rotating {target.image_id} by {deg}° and re-extracting"
        elif d.action == "crop":
            mi = imgtools.for_model(target)
            box = imgtools.clamp_box([round(c * mi.scale) for c in (d.crop_box_px or [])], target.width, target.height)
            if box is None:
                return current, [], {"error": "invalid crop box"}
            crop = imgtools.derive(target, imgtools.crop(imgtools.load(target.path), box), workdir, "crop", {"box_px": box})
            crop.image_id = f"{target.image_id}-crop{attempt}"
            images = [*g.refs, crop]
            params.update(image_id=target.image_id, box_px=box)
            msg = f"Cropping {target.image_id} at original resolution"
        elif d.action == "enhance":
            mode = d.enhance_mode or "contrast"
            enh = imgtools.derive(target, imgtools.enhance(imgtools.load(target.path), mode), workdir, "enhance", {"mode": mode})
            enh.image_id = f"{target.image_id}-{mode}"
            images = [*g.refs, enh]
            params.update(image_id=target.image_id, mode=mode)
            msg = f"Enhancing {target.image_id} ({mode})"

        self.emit("recovering", "warning", msg or d.action, invoice=gid, attempt=attempt, action=d.action)
        new = self.provider.extract(
            self._model_images(images),
            fields=fields,
            previous=self._affected_values(current, issues),
            issues=[i.model_dump(exclude_none=True) for i in issues],
            alternate=d.action == "alternate_prompt",
        )
        merged, changed = merge(current, new, fields)
        return merged, changed, params
