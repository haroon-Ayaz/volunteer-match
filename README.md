# volunteer-match

A small prototype of one part of an intelligent brokering service for volunteering, built for the TeamKinetic × NTU KTP pre-interview exercise.

It takes a volunteer's input and returns up to three ranked roles. Each role comes with a reason for the volunteer and a list of anything the coordinator still needs to check.

## Run it

You need Python 3.8 or later. There's nothing to install: no packages, accounts or API keys.

```
python volunteer_match.py              # Case A and Case B, plus the comparison
python volunteer_match.py --case A
python volunteer_match.py --case B
python volunteer_match.py --test       # self-tests (expected results written before running)
```

On some machines the command is `python3` instead of `python`.

## Browser view

```
python volunteer_match.py --ui
```

This opens a page in your browser where you can switch between Case A and Case B or change any input. The shortlist, the checks and the comparison all update as you go. The page calls the same Python functions as the command line, so there's only one copy of the matching logic. It runs locally, the fonts are built in, and it works offline. Press Ctrl+C in the terminal to stop it.

## Change the input

Start from a case and override any part of it. The same logic runs every time.

```
python volunteer_match.py --case A --clearance valid        # clearance confirmed
python volunteer_match.py --case A --max-miles 6            # willing to travel further
python volunteer_match.py --case B --text "I love reading with children"
python volunteer_match.py --days Sat,Sun --slots daytime --text "cafe and cooking"
python volunteer_match.py --case B --policy confirmed-first # alternative ranking rule
```

| Option | Meaning |
|---|---|
| `--text "..."` | The volunteer's own words. Preferences are read from this. |
| `--days` | For example `Mon,Wed` or `weekdays` |
| `--slots` | `morning`, `daytime`, `evening` |
| `--online` / `--no-online` | Whether online roles are acceptable |
| `--in-person` / `--no-in-person` | Whether in-person roles are acceptable |
| `--max-miles` | Furthest distance for in-person roles |
| `--clearance` | `valid`, `unknown` or `none` |
| `--policy` | `fit-first` (default) or `confirmed-first` |
| `--no-compare` | Hide the keyword and filter comparison |

To try different roles, edit `opportunities.csv`. Keep the same four columns, copied word for word from the record.

## How it works (all in `volunteer_match.py`)

1. **Read** the records exactly as supplied.
2. **Parse** the day, time, mode (online or in person) and distance from the record's own text. This restructures what the record states and adds nothing.
3. **Derive** two things the record doesn't state, which are labelled as derived throughout:
   - **Activity concepts**, from a small hand-built word list (`CONCEPTS`). This is how "digital support skills" finds "online forms" and "smartphone basics".
   - **Format**: one to one, group or team, from cues such as "individually" or "alongside a small team".
4. **Check hard constraints** before any ranking: time, online or in person, distance, and the safeguarding requirement. Each check is *pass*, *fail* or *unknown*.
   - Any fail means the role is **excluded**.
   - Any unknown means the role is **unconfirmed**. It stays in, but is clearly flagged with what needs checking.
   - All passes means the role is **eligible**.

   A missing fact is never filled in to make a role fit.
5. **Score fit on preferences only**: 0.6 for activity overlap plus 0.4 for format match, giving a **strong** (≥ 0.8), **viable** (≥ 0.4) or **weak** fit.
6. **Rank** strong and viable roles, up to three. By default fit comes first, and confirmed roles come before unconfirmed ones within the same fit tier.

Hard constraints come from structured inputs, not from the free text. Preferences come from the free text. That split is deliberate: misreading a preference costs a slightly worse ranking, but misreading a constraint sends someone to a role they can't do.

## Files

- `volunteer_match.py`: all the logic, the two cases, the comparison and the self-tests
- `opportunities.csv`: the seven fictional records from the brief, unchanged
- `ui.html`: the browser view, served by `--ui`
- `results.txt`: output of `python volunteer_match.py` for both cases
