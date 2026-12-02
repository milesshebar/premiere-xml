These are three evaluation scenarios in the shape of Anthropic's skill best-practices doc (skills, query, files, expected_behavior); they were written from the skill's own description, body and quirks log, not run.
There is no runner: a person (or a fresh Claude session) reads a query, does the task with the skill loaded, and checks the expected_behavior list.
All three are safe to run by hand if the output XML goes to a scratch folder and `ppro_gate.py` is run in scan mode only (never `--fix`, which rewrites media in place).
