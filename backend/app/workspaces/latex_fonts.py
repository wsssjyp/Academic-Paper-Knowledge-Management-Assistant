"""Repair literal fontspec filename casing for portable template imports.

Only unambiguous bundled font references are changed. This is deliberately not
a TeX interpreter: computed paths, font names and commented commands stay intact.
"""
import re
from pathlib import PurePosixPath


FONT_TYPES = {'.ttf', '.ttc', '.otf'}
FONT_COMMAND = re.compile(
    r'^[ \t]*\\(?:set(?:CJK)?(?:main|sans|mono)font|'
    r'(?:new|renew)(?:CJK)?fontfamily\s*\\[A-Za-z@]+)\s*'
    r'(?:\[[^\[\]%]*\]\s*)?\{(?P<font>[^{}\r\n]+)\}'
    r'(?:[ \t]*\[[^\[\]%]*\])?', re.MULTILINE,
)


def normalize_font_references(files: dict[str, str], assets: dict) -> tuple[dict, list[dict]]:
    fonts = {}
    for path in assets:
        if PurePosixPath(path).suffix.lower() in FONT_TYPES:
            fonts.setdefault(path.casefold(), []).append(path)
    corrections = []
    result = files.copy()
    for path, source in files.items():
        if PurePosixPath(path).suffix.lower() not in {'.tex', '.cls', '.sty'}:
            continue

        def replace(match):
            font = match['font']
            if PurePosixPath(font).suffix.lower() not in FONT_TYPES:
                return match[0]
            options = ','.join(re.findall(r'\[([^\[\]]*)\]', match[0]))
            directory = re.search(r'(?:^|,)\s*Path\s*=\s*(?:\{([^{}]*)\}|([^,]*))', options)
            prefix = ((directory[1] if directory[1] is not None else directory[2]).strip()
                      if directory else '')
            # Do not guess how TeX macros or paths outside the project resolve.
            if any(c in prefix + font for c in ('\\', '#', '$', '%', '{', '}')):
                return match[0]
            reference = PurePosixPath(prefix) / font
            if reference.is_absolute() or '..' in reference.parts:
                return match[0]
            candidates = fonts.get(str(reference).casefold(), [])
            if len(candidates) != 1:
                return match[0]
            actual = PurePosixPath(candidates[0])
            # A Path directory mismatch requires an explicit source edit; avoid
            # changing unrelated options or resolving paths relative to includes.
            if actual.parent != reference.parent:
                return match[0]
            replacement = font[:-len(PurePosixPath(font).name)] + actual.name
            if replacement == font:
                return match[0]
            corrections.append({'path': path, 'original': font, 'replacement': replacement})
            start, end = match.start('font') - match.start(), match.end('font') - match.start()
            return match[0][:start] + replacement + match[0][end:]

        result[path] = FONT_COMMAND.sub(replace, source)
    return result, corrections
