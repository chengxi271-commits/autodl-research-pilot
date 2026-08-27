# Contributing

Contributions that improve a real scheduling decision, API contract, or supported research workflow are welcome.

1. Open an issue describing the observable failure or missing workflow.
2. Add or update the smallest test that would fail before the change and pass after it.
3. Run `python -m unittest discover -s tests -v`.
4. Keep prices, tokens, hostnames, passwords, and project data out of fixtures.
5. Link current AutoDL documentation when changing an endpoint or billing rule.

The project follows a proportionate testing rule: add checks when their result changes planning or execution, not as ceremonial scaffolding.
