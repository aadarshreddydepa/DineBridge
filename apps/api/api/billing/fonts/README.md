# Fonts for bill PDFs

`api/billing/document.py` loads these files with `@font-face`. A bill is never drawn with a font
installed on the machine, so the same bill looks the same on every server.

| Family | Files | Version |
|---|---|---|
| Noto Sans (Latin, digits, ₹) | `NotoSans-Regular.ttf`, `NotoSans-Bold.ttf` | 2.015 |
| Noto Sans Devanagari | `NotoSansDevanagari-{Regular,Bold}.ttf` | 2.007 |
| Noto Sans Bengali | `NotoSansBengali-{Regular,Bold}.ttf` | 3.011 |
| Noto Sans Gujarati | `NotoSansGujarati-{Regular,Bold}.ttf` | 2.106 |
| Noto Sans Gurmukhi | `NotoSansGurmukhi-{Regular,Bold}.ttf` | 2.004 |
| Noto Sans Kannada | `NotoSansKannada-{Regular,Bold}.ttf` | 2.006 |
| Noto Sans Malayalam | `NotoSansMalayalam-{Regular,Bold}.ttf` | 2.104 |
| Noto Sans Oriya | `NotoSansOriya-{Regular,Bold}.ttf` | 2.007 |
| Noto Sans Tamil | `NotoSansTamil-{Regular,Bold}.ttf` | 2.004 |
| Noto Sans Telugu | `NotoSansTelugu-{Regular,Bold}.ttf` | 2.005 |

Source: `https://github.com/notofonts/notofonts.github.io`, commit
`e785e59e4275d8f69cdb745a2c45a1d02fd50414`, path `fonts/<Family>/hinted/ttf/<Family>-<Weight>.ttf`
(static, hinted TrueType). `OFL.txt` is `fonts/LICENSE` of the same commit.

Licence: SIL Open Font License 1.1 (`OFL.txt`), copyright The Noto Project Authors. The licence
allows bundling and embedding in documents; the files must stay unmodified and keep their names,
and `OFL.txt` must stay next to them.

`SHA256SUMS` lists the SHA-256 of every file here: `shasum -a 256 -c SHA256SUMS`.

To add a script (Urdu is not bundled): add both weights from the same repository, add the family
to `FONT_FAMILIES` in `document.py`, add the checksums and a row above, and add a word of that
script to `OTHER_SCRIPTS` in `tests/test_bill_document.py`. To upgrade a font, replace the files,
the checksums and the version here in one commit, and look at the rendered samples
(`python -m api.billing.render_check <directory>`) before merging: glyph shapes and line breaks
can move.
