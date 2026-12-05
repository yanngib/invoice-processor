import Editor, { loader } from '@monaco-editor/react'
import * as monaco from 'monaco-editor/editor/editor.api'
import 'monaco-editor/language/json/monaco.contribution'
import editorWorker from 'monaco-editor/editor/editor.worker?worker'
import jsonWorker from 'monaco-editor/language/json/json.worker?worker'

// Bundle Monaco locally instead of loading it from a CDN.
self.MonacoEnvironment = {
  getWorker(_: unknown, label: string) {
    return label === 'json' ? new jsonWorker() : new editorWorker()
  },
}
loader.config({ monaco })

export function JSONViewer({ text }: { text: string }) {
  return (
    <Editor
      height="100%"
      language="json"
      value={text}
      theme="vs"
      options={{
        readOnly: true,
        domReadOnly: true,
        minimap: { enabled: false },
        fontSize: 12,
        scrollBeyondLastLine: false,
        wordWrap: 'on',
        folding: true,
        renderLineHighlight: 'none',
        automaticLayout: true,
      }}
    />
  )
}
