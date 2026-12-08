// Spreekt zinnen uit met Kokoro-82M (Apache 2.0) – dezelfde stem als FreqHeal: "af_nicole".
// Gebruik: node kokoro.mjs <jobs.json>
//   jobs.json = { "voice": "af_nicole", "speed": 0.85, "jobs": [ { "text": "...", "out": "/pad/zin.wav" }, ... ] }
// Laadt het model één keer en schrijft per zin een WAV (24 kHz mono). Voortgang op stdout: "PROGRESS i n".
import { readFileSync, renameSync } from "node:fs";
import { KokoroTTS } from "kokoro-js";

const spec = JSON.parse(readFileSync(process.argv[2], "utf8"));
const tts = await KokoroTTS.from_pretrained("onnx-community/Kokoro-82M-v1.0-ONNX", { dtype: "q8", device: "cpu" });
console.log("READY");
let i = 0;
for (const job of spec.jobs) {
  const audio = await tts.generate(job.text, { voice: spec.voice || "af_nicole", speed: job.speed ?? spec.speed ?? 0.85 });
  const tmp = job.out + ".tmp.wav";
  await audio.save(tmp);
  renameSync(tmp, job.out);          // pas na een volledige zin zichtbaar in de cache
  console.log(`PROGRESS ${++i} ${spec.jobs.length}`);
}
