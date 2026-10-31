from app.workspaces.latex_fonts import normalize_font_references


def test_literal_font_options_before_or_after_and_nested_resources():
    files = {'main.tex': r'\setmainfont[Path={fonts/}]{latin.OTF}' + '\n'
             + r'\setCJKmainfont{SimSun.ttc}[Path=./SimSun/,Extension=.ttc]',
             'style.sty': r'\newCJKfontfamily\kaishu{fonts/kaiti.ttf}'}
    fixed, corrections = normalize_font_references(files,
        {'fonts/LATIN.otf': {}, 'SimSun/SIMSUN.TTC': {}, 'fonts/KAITI.TTF': {}})
    assert '{LATIN.otf}' in fixed['main.tex']
    assert '{SIMSUN.TTC}' in fixed['main.tex']
    assert '{fonts/KAITI.TTF}' in fixed['style.sty']
    assert len(corrections) == 3
    assert 'latin.OTF' in files['main.tex']  # Input snapshot stays immutable.
    assert normalize_font_references(fixed,
        {'fonts/LATIN.otf': {}, 'SimSun/SIMSUN.TTC': {}, 'fonts/KAITI.TTF': {}}) == (fixed, [])


def test_do_not_guess_system_fonts_macros_comments_missing_or_ambiguous_paths():
    source = '\n'.join([
        r'% \setmainfont{latin.otf}[Path=fonts/]',
        r'\setmainfont{Times New Roman}',
        r'\setmainfont{latin.otf}[Path=\fontdir/]',
        r'\setmainfont{latin.otf}[Path=../fonts/]',
        r'\setmainfont{latin.otf}[Path=/fonts/]',
        r'\setmainfont{missing.otf}[Path=fonts/]',
        r'\setmainfont{latin.otf}[Path=other/]',
        r'\setmainfont{latin.otf}[Path=ambiguous/]',
    ])
    files = {'main.tex': source, 'notes.md': r'\setmainfont{fonts/latin.otf}'}
    assets = {'fonts/LATIN.otf': {}, 'ambiguous/LATIN.otf': {}, 'ambiguous/Latin.otf': {}}
    assert normalize_font_references(files, assets) == (files, [])
