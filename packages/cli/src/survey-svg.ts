/**
 * Draws parts of a drawing as SVG, for the survey forms (survey/lav_opmaalingsskema.py).
 * Only the objects on the named layers are drawn, with OpenCalque's own drawing code.
 *
 *   survey-svg <drawing.opencalque> <request.json> <out-folder>
 *
 * request.json: { "layers": ["A.Wall", ...], "jobs": [{ "name": "overview", "area": { "minX": 0, "minY": 0, "maxX": 8000, "maxY": 6000 } }] }
 * Each job writes <out-folder>/<name>.svg. Without "area" the SVG is framed around the objects.
 * Prints a JSON object with the viewBox of every file written.
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pagesOf, parseDocument, svgBox, toSVG } from '@opencalque/core'
import { standardRegistry } from '@opencalque/warehouse'

type Area = { minX: number; minY: number; maxX: number; maxY: number }
type Request = { layers: string[]; jobs: { name: string; area?: Area; only?: string[] }[] }

const [file, requestFile, outDir] = process.argv.slice(2)
if (!file || !requestFile || !outDir) {
  console.error('Usage: survey-svg <drawing.opencalque> <request.json> <out-folder>')
  process.exit(2)
}

/** Layer names compared without case and punctuation, as the survey script does. */
const plain = (s: string) => s.toLowerCase().replace(/[^a-z0-9æøå]+/g, ' ').trim()

const readJson = (path: string) => JSON.parse(readFileSync(path, 'utf8').replace(/^\uFEFF/, ''))
const request: Request = readJson(requestFile)
const doc = structuredClone(parseDocument(readJson(file)))
// The survey decides what is drawn, not what is switched on or off in the editor.
const showAll = (thing: Record<string, unknown>) => {
  for (const key of ['visible', 'shown', 'show', 'on']) if (key in thing) thing[key] = true
  for (const key of ['hidden', 'off']) if (key in thing) thing[key] = false
}
for (const layer of Object.values((doc as unknown as { layers?: Record<string, Record<string, unknown>> }).layers ?? {})) showAll(layer)
for (const node of Object.values(doc.nodes)) showAll(node as unknown as Record<string, unknown>)
const wanted = new Set(request.layers.map(plain))
const layers = ((doc as unknown as { layers?: Record<string, { name?: string }> }).layers ?? {}) as Record<string, { name?: string }>
const layerIds = new Set(Object.entries(layers).filter(([, layer]) => wanted.has(plain(layer.name ?? ''))).map(([id]) => id))
for (const name of request.layers) {
  if (![...Object.values(layers)].some((layer) => plain(layer.name ?? '') === plain(name))) console.error(`warning: no layer called ${name}`)
}

const only = Object.values(doc.nodes)
  .filter((node) => node.type !== 'page' && layerIds.has((node as { layer?: string }).layer ?? ''))
  .map((node) => node.id)

const registry = standardRegistry()
const page = pagesOf(doc)[0].id
mkdirSync(outDir, { recursive: true })
const written: Record<string, number[]> = {}
for (const job of request.jobs) {
  const svg = toSVG(doc, page, registry, { only: job.only ?? only, area: job.area })
  writeFileSync(join(outDir, `${job.name}.svg`), svg)
  const box = svgBox(svg)
  written[job.name] = [box.minX, box.minY, box.maxX - box.minX, box.maxY - box.minY]
}
console.log(JSON.stringify({ objects: only.length, files: written }))