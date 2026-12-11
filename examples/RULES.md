# search-api — rules

The scenes of [config.example.json](config.example.json) point at the sections of a file like this one. The hook reads the lines under a `## Required rules` heading and gives the agent what follows the arrow, with the path to the whole section. A rule reads as "what went wrong → what to do": the part before the arrow keeps the reason in the file, and the part after it is what the agent receives. Keep prose out of that heading's section, or it is read as a rule.

With `"language": "ja"` the heading is `必須` instead; `docs/records.md` has the table of the words.

## Migrations

### Required rules

- A migration ran without a database file and rebuilt the index from nothing → name the database file in the migration command before running it.
- Two migrations with the same parent left the history forked → rebase the new migration onto the current head before committing it.

## Releases

### Required rules

- A tag is public as soon as it is pushed → run the tests before tagging.
- The version in two files disagreed → write it in `pyproject.toml` only, and let the build read it from there.

## Notes

The `release` scene of the example config makes the first release rule binding: `"step": "stop:each:\\bpytest\\b"` refuses `git tag`, `twine upload` and `npm publish` until `pytest` has run in the same context.
