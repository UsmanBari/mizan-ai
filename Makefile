# Rebuild every results table of the paper from the logged runs (no API calls).
PY ?= python
results:
	cd eval && $(PY) score_stages.py && $(PY) score_folds.py && $(PY) agent_metrics.py && $(PY) make_results.py && $(PY) make_figures.py

test:
	cd backend && $(PY) -m pytest -q

paper:
	cd paper && pdflatex -interaction=nonstopmode mizan_paper.tex && pdflatex -interaction=nonstopmode mizan_paper.tex

.PHONY: results test paper
