// node build.mjs [--out <file>] [--watch]   ->  view.js (one file, minified)
import { build, context } from "esbuild";
const arg = (n, d) => { const i = process.argv.indexOf("--" + n); return i > 0 ? process.argv[i + 1] : d; };
const options = {
  entryPoints: ["src/index.js"], outfile: arg("out", "../nvr_timeline/app/static/view.js"), bundle: true, format: "esm", minify: true,
  target: ["chrome111", "safari16.4"], legalComments: "none", logLevel: "info",
};
if (process.argv.includes("--watch")) await (await context(options)).watch();
else await build(options);
