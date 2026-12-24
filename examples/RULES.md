# Cheminformatics workflow rules (`examples/RULES.md`)

An optional `scenes.tsv` file maps user prompts, shell commands, or target file globs to a section of a rules or `SKILL.md` file (`<file>#<section heading>`, the file path relative to `scenes.tsv`):

```tsv
scene	prompt_re	cmd_re	path_globs	scope	source
dataset-split	\b(split|scaffold|fold)\b	python.*split	*split*.py	domain=cheminfo	RULES.md#Dataset splitting
virtual-screen	\b(dock|screen|hit[- ]list)\b	python.*screen	*screen*.py	*	RULES.md#Virtual screening
```

## Dataset splitting

- Random splits place analogs sharing a Bemis-Murcko scaffold in both train and test folds → evaluate generalization on a Bemis-Murcko scaffold split (`mol-prep` canonicalized SMILES) and fit feature scalers on the training fold only.
- Tautomer duplicates across salt forms inflate apparent test recall → desalt and canonicalize tautomers before grouping scaffolds.

## Virtual screening

- Reactive PAINS and aggregator hits dominate top-scoring docking ranks → run structural alert filtering and record excluded counts in the dated run `README.md` before nominating purchase candidates.
