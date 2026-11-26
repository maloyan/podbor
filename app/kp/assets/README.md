# КП assets

| File | What | Source |
|---|---|---|
| `softline_logo.png` | the «softline®» logo, 381 × 75 | image 0 of `data/kp_template.pdf` (the customer's КП template), extracted with `pdfimages -png`. The organizer permitted the official logo and corporate style in the task chat on 2026-11-26. |
| `footer_slogan.png` | «We know we can / Digital Transformation and Cybersecurity Solution Service Provider», 1049 × 128, RGBA | image 1 + its soft mask (image 2) of `data/kp_template.pdf`, composed into one RGBA PNG. Same permission. |
| `fonts/OpenSans-{Light,Regular,Bold}.ttf` | Open Sans, static TTF (replaces Tahoma and Segoe UI Light of the template, which are proprietary) | https://github.com/googlefonts/opensans, branch `main`, `fonts/ttf/` (fetched 2026-11-27; font revision 3.003) |
| `fonts/OFL.txt` | SIL Open Font License 1.1 of Open Sans | https://github.com/googlefonts/opensans/blob/main/OFL.txt |

Not here on purpose: the round stamp with the signature (image 3 of the template, 346 × 287). It is a real person's
signature and the company seal; a draft that no manager has checked never carries it. The КП draws a dashed box in
its place (`app/kp/kp.py`, `SignBlock`). `tests/test_kp_multirow.py` checks that no asset is that image.

Font choice (2026-11-27): Open Sans, PT Sans and Noto Sans were rendered next to the template. At the size that gives
the template's line width (Open Sans 9.47 pt for Tahoma 9.96 pt) Open Sans has Tahoma's x-height and shapes; PT Sans
needs 10.6 pt and then its capitals are too tall; Noto Sans looks like Open Sans with a 4x larger file.
