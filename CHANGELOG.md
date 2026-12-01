# Changelog

## Version 0.1 (development)

- 2026-12-01: Added `scripts/boflex_surrogate_swap_demo.py`, a minimal reproduction of [BoFlex](https://github.com/AbolhasaniLab/BoFlex)'s surrogate- and acquisition-function swap-out concept. It exposes GP, Random Forest, and Ensemble Neural Network surrogates through a single BoTorch `Model` interface and runs one unified BO loop on the Branin test function, saving a convergence comparison plot to `reports/figures/boflex_surrogate_swap_demo.png` (explores sgbaird/honegumi#124).


- 2026-06-24: Reworded the citing sections in `README.md` and `docs/index.md` to direct readers to cite the article and to point to the preprint for those who may not have access.

- 2026-06-24: Abbreviated the npj Computational Materials badge label to "npj Comput Mater" in `README.md` and `docs/index.md`.

- 2026-06-24: Added the npj Computational Materials publication metadata (badge, full bibliographic citation, and BibTeX entry) to both `README.md` and `docs/index.md`, alongside BibTeX blocks for the arXiv preprint, while preserving the existing arXiv references. Citation metadata (publication date 2026-06-03, ISSN 2057-3960, DOI 10.1038/s41524-026-02156-0) verified against Crossref/Nature; volume and article number are omitted as they are not yet assigned.
- Feature A added
- FIX: nasty bug #1729 fixed
- add your changes here!
