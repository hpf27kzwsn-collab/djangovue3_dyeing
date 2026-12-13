import { readFileSync } from 'node:fs'
import ts from 'typescript'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

// Execute the actual setup block with injectable network, router and lifecycle hooks.
export function setupScript(component, bindings, dependencies) {
  const file = new URL('../src/plugins/' + component + '.vue', import.meta.url)
  const source = readFileSync(file, 'utf8').match(/<script setup[^>]*>([\s\S]*?)<\/script>/)[1]
  const { outputText } = ts.transpileModule(source.replace(/^import .*$/gm, ''), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  })
  const scope = { computed, onBeforeUnmount, reactive, ref, watch, ...dependencies }
  return new Function(...Object.keys(scope), outputText + '\nreturn {' + bindings + '}')(...Object.values(scope))
}

export function deferredApi() {
  const calls = []
  const api = (url, config) => new Promise((resolve, reject) => {
    calls.push({ url, config, respond: data => resolve({ data }), reject })
  })
  return { calls, api }
}
