"""The languages of WHFM: one file each in web/locales, named after its code (es.json, pt-BR.json, es-419.json) and read at the start.

A file holds everything WHFM says in that language: its own name, the interface, the maps ("map.Halo3.construct") and MCC's
menu texts ("mcc.G:17EEDE9A", with MCC's own text ID). A new language is a new file and nothing else. English is complete;
what another language lacks appears in English. `python -m whfm.texts` lists what is missing; see TRANSLATING.md.

START.txt and the messages of start.cmd are needed before WHFM runs, so they hold these texts in every language at once.
`python -m whfm.texts --write` puts them there again after a change."""

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "web" / "locales"
CODE = re.compile(r"[a-z]{2,3}(-([A-Z]{2}|\d{3}))?")
IN_THE_BOX = ("en", "es", "de")  # shown at the top as long as nobody chose others
PLURAL = re.compile(r"(.+)_(zero|one|two|few|many)")  # the forms a language can have besides the text for all other numbers
PLACEHOLDER = re.compile(r"\{\w+\}")


def load(folder):
    """{code: texts}. A file that cannot be read, or has no name for its language, is no language."""
    found = {}
    for path in sorted(folder.glob("*.json")):
        try:
            texts = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if CODE.fullmatch(path.stem) and isinstance(texts, dict) and texts.get("language_name") and all(isinstance(text, str) for text in texts.values()):
            found[path.stem] = texts
    return found


TEXTS = load(LOCALES)


def languages():
    """For the page, English first and the others by their own names. unavailable: what it says in that language when its file
    does not come; the page cannot know it then."""
    return [{"code": code, "name": texts["language_name"], "short": texts.get("language_short") or code[:2].upper(), "unavailable": text(code, "language_unavailable")}
            for code, texts in sorted(TEXTS.items(), key=lambda item: (item[0] != "en", item[1]["language_name"].casefold()))]


def text(language, key):
    return TEXTS.get(language, {}).get(key) or TEXTS["en"].get(key, key)


def every(key):
    """What this is called in each language that has a word for it."""
    return list(dict.fromkeys(texts[key] for texts in TEXTS.values() if texts.get(key)))


def problems(language):
    """What a translator still has to do, compared with English: {"missing", "unknown", "placeholders"}."""
    english, own = TEXTS["en"], TEXTS[language]
    result = {"missing": [key for key in english if not own.get(key)], "unknown": [], "placeholders": []}
    for key, value in own.items():
        form = PLURAL.fullmatch(key)
        plural = form and form[1] in english and f"{form[1]}_one" in english
        if key not in english and not plural:
            result["unknown"].append(key)
            continue
        allowed, there = set(PLACEHOLDER.findall(english[form[1] if plural else key])), set(PLACEHOLDER.findall(value))
        # "1 map" may do without the number as in English, except where this form also stands for 0 (French) or 21 (Russian).
        needed = set(PLACEHOLDER.findall(english[key])) if plural and form[2] == "one" else allowed
        if plural and language.split("-")[0] in ("fr", "pt", "ru"):
            needed |= allowed & {"{count}"}
        if value and (there - allowed or needed - there):
            result["placeholders"].append(key)
    return result


PYTHON = "https://www.python.org/downloads/windows/"


def start_guide(key="start_guide"):
    """START.txt: the guide in each language that has it, English first."""
    guides = []
    for language in languages():
        code = language["code"]
        guide = TEXTS[code].get(key)
        if guide:
            guides.append((language["name"], guide))
    return " · ".join(name for name, _ in guides) + "\n\n" + ("\n\n" + "-" * 72 + "\n\n").join(guide.strip() for _, guide in guides) + "\n"


def start_script(script):
    """start.cmd with its messages in each language, between the marks "rem [key]" and "rem [/key]"."""
    for key in ("start_installing", "start_no_python", "start_failed"):
        spoken = [TEXTS[language["code"]][key].split("\n") for language in languages() if TEXTS[language["code"]].get(key)]
        for line in (line for lines in spoken for line in lines):
            if not line.strip() or re.search(r'[%&|<>^"!()]', line):  # cmd would read them as commands
                raise ValueError(f"{key}: a line of start.cmd cannot say: {line!r}")
        blocks = [[f"echo {line}" for line in lines] + ([f"echo {PYTHON}"] if key == "start_no_python" else []) for lines in spoken]
        separator = [] if key == "start_installing" else ["echo."]
        echoed = blocks[0] + [line for block in blocks[1:] for line in separator + block]
        script, found = re.subn(rf"(?ms)^( *)rem \[{key}\]\n.*?^ *rem \[/{key}\]\n",
                                lambda mark: "".join(f"{mark[1]}{line}\n" for line in (f"rem [{key}]", *echoed, f"rem [/{key}]")), script)
        if found != 1:
            raise ValueError(f"start.cmd has no place for {key}")
    return script


def start_files():
    """{path: content} of the two files; start.cmd needs Windows line ends."""
    script = (ROOT / "start.cmd").read_bytes().decode("utf-8").replace("\r\n", "\n")
    return {ROOT / "START.txt": start_guide().encode("utf-8"), ROOT / "start.cmd": start_script(script).replace("\n", "\r\n").encode("utf-8")}


if __name__ == "__main__":
    if "--write" in sys.argv:
        for path, content in start_files().items():
            path.write_bytes(content)
        sys.exit()
    sys.stdout.reconfigure(encoding="utf-8")  # names and texts no Windows code page has together
    for language in sys.argv[1:] or TEXTS:
        found = problems(language)
        print(f"{language} ({TEXTS[language]['language_name']}): {len(TEXTS['en']) - len(found['missing'])} of {len(TEXTS['en'])} texts")
        for kind, keys in found.items():
            for key in keys[:None if len(sys.argv) > 1 else 5]:
                print(f"  {kind}: {key}" + (f" = {TEXTS['en'].get(key, '')}" if kind == "missing" else ""))
