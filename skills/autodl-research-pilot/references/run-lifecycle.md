# Run lifecycle

Use the smallest lifecycle that preserves the experiment and stops billing:

1. **Admit:** scientific go/no-go decided; local CPU or micro-data smoke passes; input, command, environment, output path, budget, and deadline are known.
2. **Quote:** read balance and any live stock available to the account; combine them with current human-supplied prices and measured throughput.
3. **Approve:** preview one bounded plan containing GPU/count, region, image, command, current-price source, expected/conservative modeled cost, budget ceiling, exact deadline, and a human stop instruction.
4. **Provision and stage:** create or reuse the instance, then send code and data through SSH or persistent storage. Keep API resource control separate from SSH data movement.
5. **Run:** launch detached from the interactive connection, write logs and checkpoints to named paths, and use bounded status checks.
6. **Verify and stop:** immediately compare snapshot `payg_price_cny` with the approved quote. In v0.1 the human/Codex operator—not a background monitor—must call power-off on price mismatch, success, failure, budget estimate, or deadline. A detached shell does not replace checkpointing.
7. **Retrieve:** pull the expected result files and confirm they are readable. Load the final checkpoint once when that checkpoint determines whether release is allowed.
8. **Release:** preview and separately confirm permanent release. If retrieval is uncertain, leave the instance powered off instead.

Do not silently alter seeds, dataset split, model, precision semantics, or evaluation procedure to fit a cheaper GPU. Return to the human with the trade-off.

Pro create has no max-price or budget-lock field. A displayed stop instruction is not automatic enforcement; keep the task attended until a real watchdog exists.
