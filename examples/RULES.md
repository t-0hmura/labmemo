# solubility-qsar — rules

The scenes of [config.example.json](config.example.json) point at the sections of a file like this one. The hook reads the lines under a `## Required rules` heading and gives the agent what follows the arrow, with the path to the whole section. A rule reads as "what went wrong → what to do": the part before the arrow keeps the reason in the file, and the part after it is what the agent receives. Keep prose out of that heading's section, or it is read as a rule.

With `"language": "ja"` the heading is `必須` instead; `docs/records.md` has the table of the words.

## Evaluation

### Required rules

- Random splits leaked shared scaffolds → use the Murcko scaffold split file for training and evaluation.
- Counterions shifted descriptor values → pass only salt-stripped canonical SMILES.

## Featurization

### Required rules

- Fitting a scaler on test data leaked test statistics → run unit tests before featurization and pass `--scaler scaler.json` on validation and test folds.
- Descriptor dimensions drifted across runs → pin the fingerprint radius and bit length in one config file.

## Notes

The `featurize` scene of the example config makes the first featurization rule binding: `"step": "stop:each:\\bpytest\\b"` refuses `python featurize.py` until `pytest` has run in the same context.
