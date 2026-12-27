// node build.mjs [--out <file>] [--watch]   ->  view.js (one file, minified), and the cards for a dashboard, which bring it there
import { build, context } from "esbuild";
const arg = (n, d) => { const i = process.argv.indexOf("--" + n); return i > 0 ? process.argv[i + 1] : d; };
const both = { bundle: true, format: "esm", minify: true, target: ["chrome111", "safari16.4"], legalComments: "none", logLevel: "info" };
const options = { ...both, entryPoints: ["src/index.js"], outfile: arg("out", "../nvr_timeline/app/static/view.js") };
if (process.argv.includes("--watch")) await (await context(options)).watch();
else {
  await build(options);
  await build({ ...both, entryPoints: ["src/cards.js"], outfile: "../dashboard/nvr-timeline-cards.js",
    banner: { js: "// NVR Timeline's cards for a dashboard: how to use them is in web/src/cards.js and in the app's documentation. Built with web/build.mjs." } });
}
