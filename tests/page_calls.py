"""Every name a page calls like a function, that the page never defines and the browser doesn't provide."""
import re, sys, pathlib
BUILTINS = set("""
alert void atob btoa clearInterval clearTimeout confirm console decodeURIComponent encodeURIComponent encodeURI decodeURI
fetch getComputedStyle isFinite isNaN parseFloat parseInt prompt queueMicrotask requestAnimationFrame cancelAnimationFrame
requestIdleCallback setInterval setTimeout structuredClone createImageBitmap
Array Boolean Date Error Map Math Number Object Promise RegExp Set String Symbol JSON URL URLSearchParams Intl Blob
FileReader FormData Image Event CustomEvent AbortController TextDecoder TextEncoder WeakMap WeakSet BigInt Uint8Array
if for while switch catch function return typeof await new super import
""".split())
def source(name: str) -> str:
    """A page with the look and code it loads from its own files (ui.css, ui-*.js) put back in."""
    p = pathlib.Path(name)
    s = p.read_text()
    s = re.sub(r'<script src="/(ui-[\w-]+\.js)[^"]*"></script>', lambda m: "<script>" + (p.parent / m.group(1)).read_text() + "</script>", s)
    return re.sub(r'<link rel="stylesheet" href="/(ui\.css)[^"]*">', lambda m: "<style>" + (p.parent / m.group(1)).read_text() + "</style>", s)


def missing(name: str) -> list[str]:
    s = source(name)
    code = "\n".join(re.findall(r"<script>(.*?)</script>", s, re.S)) if name.endswith(".html") else s
    if name.endswith(".html"):
        code += "\n" + "\n".join(re.findall(r'on[a-z]+="([^"]*)"', s))      # onclick="..." handlers
    code_nostr = re.sub(r"//[^\n]*", "", code)
    defined = set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)", code)) | \
        set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", code)) | \
        set(re.findall(r"\b(?:const|let|var)\s+\{([^}]*)\}", code) and sum([re.findall(r"[A-Za-z_$][\w$]*", x) for x in re.findall(r"\b(?:const|let|var)\s+\{([^}]*)\}", code)], [])) | \
        set(re.findall(r"\(([A-Za-z_$][\w$]*)\)\s*=>", code)) | set(re.findall(r"\b([A-Za-z_$][\w$]*)\s*=>", code)) | \
        set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", code))
    for params in re.findall(r"\bfunction\s*[\w$]*\s*\(([^)]*)\)", code) + re.findall(r"\(([^()]*)\)\s*=>", code):
        defined |= set(re.findall(r"[A-Za-z_$][\w$]*", params))
    calls = set(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", code_nostr))
    return sorted(c for c in calls - defined - BUILTINS if not c[0].isupper() or c in ("GSPad",))


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(name, "->", missing(name) or "none")
