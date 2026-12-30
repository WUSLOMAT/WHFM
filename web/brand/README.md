# WHFM brand files

The sidebar and file icons use the app theme when embedded inline. The wordmark uses selectable text so copying it gives “WHFM” on one line.

| File | Design | Use |
|---|---|---|
| `08-doc-ring-umlauf.svg` | Ring around a document | Sidebar mark in `web/index.html`, cropped to `2 6 44.4 38` with IDs prefixed `brand-mark-` |
| `w-ring-kerbe.css` | Text with a masked ring and a notch at each end | `.wordmark` in `web/styles.css`, laid out with inline blocks |
| `r1-ring-akzent.svg` | W with ring followed by HFM | Alternative SVG wordmark |
| `07-doc-ring-w.svg` | W with ring on a filled document | “Show file” in `web/app.js` (`FILE_ICON`) |
| `favicon.svg` | W without ring on a dark tile | Browser tab icon in `web/index.html` |
| `favicon-mono.svg` | Monochrome version of the favicon | Browser tab icon in black and white mode |
| `app-icon.svg` | W with ring on a dark tile | For sizes of at least 48 px |

The favicon uses a fixed palette. The color version uses `#101613`, `#b5ed85` and `#425440` for the tile, letter and border. The monochrome version uses `#111111`, `#e6e6e6` and `#4a4a4a` respectively.
