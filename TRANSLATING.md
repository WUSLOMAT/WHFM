# Translating WHFM

Every language is one file in `web/locales`, named after its code: `es.json`, `fr.json`, `nb.json`, `pt-BR.json`. A new language is a new file and nothing else. `en.json` is the original and always complete; what another file lacks appears in English.

`python -m whfm.texts es` lists what is missing, which keys do not exist, and where a placeholder got lost. The tests check the same. `python -m whfm.texts --write` puts the `start_…` texts of all languages into `START.txt` and `start.cmd`. `build_windows.py` uses `portable_guide` for the standalone copy of `START.txt`.

## What is in a file

| Keys | What | Where the words come from |
|---|---|---|
| `language_name`, `language_short` | the language's own name and what the box at the top shows (`NO` for `nb`) | |
| `unit_…` | how a number is written with its unit, KB and MB | the language's usual way, for example `{value} %` |
| `map.<game>.<file>` | the base maps | the game itself |
| `mcc.<text ID>` | MCC's menu texts for the settings of game types: weapons, traits, rules | MCC's own text files, same ID |
| `start_guide`, `portable_guide`, `start_installing`, `start_no_python`, `start_failed` | the guides for the source and standalone packages and the messages of `start.cmd` | translated; lines of at most 78 characters, and in the last three none of `% & | < > ^ " ! ( )` |
| all others | WHFM's interface | translated |

Leave a key out rather than guess. For a language MCC does not have, leave out all of `map.` and `mcc.`: players know the English names.

## Rules

- **Placeholders** such as `{count}`, `{name}` or `{profile}` stay exactly as they are, in any order. None may be lost or added.
- **One and many:** `key_one` is for one, `key` for all other numbers. `_one` may do without the number (“1 map”), but not in languages that also use it for other numbers, as French and Portuguese do for 0 and Russian for 21: there it needs `{count}`. Languages with more forms add `key_few` or `key_many`, named as in the Unicode plural rules.
- **Keep it short.** Texts may be 40 % longer than in English; the page is tested with that. Very little room: `detail_level`, the names of the detail levels, `label_…` and `list_…` (buttons in one row), `badge_…`, the tabs of the settings, `language_short` (2 or 3 letters).
- **Say what a button does** with the verb form usual for buttons in that language, and use the same form everywhere.
- **Address** the user as MCC does in that language; count in its text files when in doubt. MCC's Russian says `вы`, for example. For a language MCC does not have, say it the way games usually do (Norwegian: `du`).
- **Words of the game** are MCC's words, also in the interface: film, game type, map variant, screenshot, private files.
- **No explanations** that English does not have.
- **Names stay:** WHFM, MCC, Project Reclaimer, Xbox, PlayerDB, Steam Workshop, `Temporary`, `LocalFiles`, file endings, and what stands in `backticks` or is a path.
- **Game modes** (`mode_1` to `mode_12`) keep their English names, in every language.
- Quotation marks, spaces before `:` or `%` and decimal signs follow the language.

## Words that must be the same everywhere

Choose one word for each and keep it in all texts. German is given as an example.

| English | Meaning | German |
|---|---|---|
| library | WHFM's own collection | Bibliothek |
| archive (verb), archived | copy a file from MCC into the library | archivieren, archiviert |
| install | copy it from the library back into MCC | installieren |
| map variant | a map saved in Forge | Kartenvariante |
| base map | the untouched map of the game | Grundkarte |
| game type | a saved set of rules | Spieltyp |
| film | a recorded match | Film |
| folder | a folder in the library, never one on the disk where that could be mixed up | Ordner |
| label | a tag for map variants; several on one variant are possible | Label |
| list | all map variants with one label | Liste |
| versions, group | several variants of the same map kept together | Versionen, Gruppe |
| recycle bin | the one of Windows, with its Windows name | Papierkorb |
| profile | a folder of one Xbox account in MCC | Profil |
| rating, stars | one to five stars | Bewertung, Sterne |
| screenshot, large view | pictures of a variant | Screenshot, Großansicht |
| beyond MCC's limits | more than 50 variants or 12 films in one place | über die MCC-Grenzen hinaus |

Every translation is read by two others before it goes out, in the page as well as in the file: a button has to say what happens, and a number has to fit at 0, 1, 2, 5 and 21.
