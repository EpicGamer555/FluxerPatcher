// Vanilla stub for hunspell-asm.
//
// Fluxer only reaches for hunspell-asm when WINDOWS/macOS spellchecking is
// switched away from the native Electron engine (see setSpellCheckerLanguages:
// the default "auto"/"system" mode never loads it on win32/darwin; on Linux it
// is the fallback engine).  The original package is a 790 KB asm.js/wasm
// bundle, so the slim build replaces it with this loader that fails cleanly;
// Fluxer's own try/catch then degrades spellcheck as "unavailable" instead of
// crashing.  Windows and macOS keep Electron's native spellchecker.

export function loadModule() {
  return Promise.reject(
    new Error("hunspell-asm is not bundled in this slim Fluxer build; use the system spellchecker"),
  );
}

export default { loadModule };
