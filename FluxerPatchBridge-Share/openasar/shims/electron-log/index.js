// Vanilla electron-log replacement used by the OpenAsar-style slim build.
//
// Fluxer only uses: log.debug/info/warn/error, log.transports.file.level,
// .file.sync, .file.resolvePathFn, .file.getFile(), .transports.console.level.
// This keeps the same file + console output behaviour in ~100 lines instead of
// the full 72 KB package (and nothing else from npm).

import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import util from "node:util";

const LEVELS = { error: 0, warn: 1, info: 2, verbose: 3, debug: 4, silly: 5 };
const DEFAULT_LEVEL = "info";

function levelValue(level) {
  if (typeof level === "number") return level;
  if (level === false || level === "false" || level == null) return -1; // disabled
  return LEVELS[String(level).toLowerCase()] ?? LEVELS[DEFAULT_LEVEL];
}

function stamp(now = new Date()) {
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())} ${p(now.getHours())}:${p(now.getMinutes())}:${p(now.getSeconds())}.${p(now.getMilliseconds(), 3)}`;
}

let mr = null;
function electronApp() {
  if (mr === null) {
    try {
      // Lazy so this module can also be imported by plain Node (tests).
      mr = createRequire(import.meta.url)("electron").app ?? false;
    } catch {
      mr = false;
    }
  }
  return mr;
}

function defaultLogDir() {
  const app = electronApp();
  try {
    if (app && typeof app.getPath === "function") return app.getPath("logs");
  } catch {}
  return null;
}

const fileTransport = {
  level: DEFAULT_LEVEL,
  sync: true,
  maxSize: 0,
  fileName: undefined,
  resolvePathFn: undefined,
  archiveLogFn: undefined,
  format: undefined,
  getFile() {
    const filePath = resolveFilePath();
    return filePath ? { path: filePath } : null;
  },
};

const consoleTransport = {
  level: DEFAULT_LEVEL,
  format: undefined,
  writeFn: undefined,
};

function resolveFilePath() {
  const file = fileTransport;
  try {
    if (typeof file.resolvePathFn === "function") {
      const out = file.resolvePathFn({ fileName: file.fileName });
      if (typeof out === "string" && out) return out;
    }
  } catch {}
  const dir = defaultLogDir();
  if (!dir) return null;
  return path.join(dir, file.fileName || "main.log");
}

function writeFile(levelName, text) {
  const file = fileTransport;
  if (levelValue(file.level) < LEVELS[levelName]) return;
  const target = resolveFilePath();
  if (!target) return;
  const line = file.format ? file.format({ data: [text], level: levelName, message: text }) : `[${stamp()}] [${levelName}] ${text}`;
  try {
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.appendFileSync(target, line + "\n", "utf8");
  } catch {
    // logging must never take down the app
  }
}

function writeConsole(levelName, text) {
  const c = consoleTransport;
  if (levelValue(c.level) < LEVELS[levelName]) return;
  const line = c.format ? c.format({ data: [text], level: levelName, message: text }) : `[${levelName}] ${text}`;
  try {
    if (typeof c.writeFn === "function") return c.writeFn({ level: levelName, message: text });
    if (levelName === "error") console.error(line);
    else if (levelName === "warn") console.warn(line);
    else console.log(line);
  } catch {}
}

function write(levelName, scope, args) {
  let text = util.format(...args);
  if (scope) text = `[${scope}] ` + text;
  writeFile(levelName, text);
  writeConsole(levelName, text);
}

function makeLogger(scope) {
  const emit = (levelName) => (...args) => write(levelName, scope, args);
  const logger = {
    error: emit("error"),
    warn: emit("warn"),
    info: emit("info"),
    verbose: emit("verbose"),
    debug: emit("debug"),
    silly: emit("silly"),
    log: emit("info"),
    transports: { file: fileTransport, console: consoleTransport },
    scope: (name) => makeLogger(scope ? `${scope}:${name}` : name),
  };
  return logger;
}

const log = makeLogger("");

log.transports.file = fileTransport;
log.transports.console = consoleTransport;
// The app never enables the network/IPC transports; keep them inert.
log.transports.remote = { level: false };
log.transports.ipc = { level: false };
log.initialize = () => {};
log.errorHandler = { start() {}, stop() {} };
log.hooks = [];
log.getFile = () => fileTransport.getFile();

export default log;
export { fileTransport as transports };
