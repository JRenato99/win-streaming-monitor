"""
Smoke check for the dashboard's inline JavaScript.

The template is a Python string holding JS. A stray backslash escape (\\n in a
string or even in a JS comment) gets consumed by Python and emitted as a real
newline, which breaks the whole inline <script> — every button silently stops
working while the page still renders fine. This catches that before a restart.

Run:  python src/check_dashboard.py
"""
import re
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def extract_script(html):
    m = re.search(r'<script>(.*?)</script>', html, re.S)
    return m.group(1) if m else None


def check():
    from server import HTML_TEMPLATE

    problems = []

    script = extract_script(HTML_TEMPLATE)
    if not script:
        problems.append('No se encontró el bloque <script> en HTML_TEMPLATE.')
        return problems

    # A JS string literal can never span a raw newline: an odd number of
    # unescaped quotes on a line means Python ate an escape and split it.
    for lineno, line in enumerate(script.splitlines(), 1):
        code = re.sub(r'//.*$', '', line)
        for quote in ("'", '"'):
            # Count unescaped quotes; an odd number means the literal is left open.
            n = len(re.findall(r"(?<!\\)" + quote, code))
            if n % 2:
                problems.append(
                    f"Línea {lineno} del script: comilla {quote} sin cerrar "
                    f"-> {line.strip()[:80]}"
                )

    # 3. Every function the HTML calls via onclick must actually be defined.
    handlers = set(re.findall(r'onclick="(\w+)\(', HTML_TEMPLATE))
    defined = set(re.findall(r'function\s+(\w+)\s*\(', script))
    missing = sorted(handlers - defined)
    if missing:
        problems.append(f"onclick sin función definida: {', '.join(missing)}")

    return problems


if __name__ == '__main__':
    issues = check()
    if issues:
        print('DASHBOARD JS: FALLA')
        for i in issues:
            print('  -', i)
        sys.exit(1)
    print('DASHBOARD JS: OK (script íntegro, handlers definidos)')
