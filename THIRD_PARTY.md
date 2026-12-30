# Credits and included material

WHFM is an independent fan project by Wuslomat (Wuslo). The [MIT license](LICENSE) covers WHFM code. Third-party software, game material and product marks remain subject to their own terms.

## Game references

- Halo and Halo: The Master Chief Collection are Microsoft game properties. WHFM uses game, map and mode names to identify compatible files. It has no affiliation with Microsoft, Halo Studios or Project Reclaimer.
- The `map.*` and `mcc.*` entries in `web/locales` include base map names and MCC menu strings. See [translation sources](TRANSLATING.md).
- The files in `whfm/resources` contain map references, game type identifiers and numerical rule data. The Halo 3 weapon and vehicle ordering follows the Halo 3 Editing Kit. See the [format notes](docs/guide.md).
- The MCC and Project Reclaimer symbols identify their respective sources in the interface. WHFM’s own application marks are described in [the brand notes](web/brand/README.md).

## Runtime components

The Windows ZIP includes CPython, Pillow and WebView2 components. The archive contains notices under `licenses/` and `runtime/`. The versions, download locations and checksums are recorded in `build_windows.py` and the desktop build scripts. The Mac preview uses a local Python installation and the dependency listed in `requirements.txt`.
