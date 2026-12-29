// Observe the real renderer's startup requests before any response arrives.
import { readFileSync } from "node:fs";
import { runInThisContext } from "node:vm";

const [, , pageURL, baseURL, ...scripts] = process.argv;
const requests = [];

globalThis.location = new URL(pageURL);
globalThis.document = { documentElement: {}, querySelector: () => null, addEventListener() {} };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.window = { addEventListener() {} };
globalThis.fetch = path => {
  requests.push(new URL(path, baseURL).pathname);
  // A pending request gives the script no server response or page data.
  return new Promise(() => {});
};

for (const filename of scripts) {
  runInThisContext(readFileSync(filename, "utf8"), { filename });
}
console.log(JSON.stringify(requests));
