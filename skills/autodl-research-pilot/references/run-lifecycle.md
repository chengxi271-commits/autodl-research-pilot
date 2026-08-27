# Run lifecycle

Use the shortest lifecycle that preserves the experiment and stops billing.

1. **Admit.** Freeze the scientific contract and run a representative smoke test. Know the input, success artifact, command, environment, checkpoint/resume path, budget, and deadline.
2. **Discover.** Choose the product path. Enterprise Elastic reads wallet and filtered stock through the API, adding deployments and images when the token has access. Personal Pro reads account state and uses a current console quote for a new rental.
3. **Plan.** Compare workload throughput, VRAM, setup/transfer time, conservative total cost, and completion time. Prefer measured same-workload evidence over generic GPU rank.
4. **Approve.** Preview one request with a unique run name, product, GPU/count, region, image and source (`private` or `public`), command, CPU/RAM, price source or Elastic ceiling, total cost, deadline, persistence path, and stop behavior.
5. **Provision and stage.** Create only after approval. Move hot data to local storage and keep the durable copy in file/object storage. API resource control and SSH data movement remain separate.
6. **Run and observe.** Elastic finite training stays in the foreground so command exit owns the container lifecycle. Pro SSH training runs in `screen`, `tmux`, or a Jupyter terminal. Both write named logs and checkpoints.
7. **Diagnose what is measured.** Read process/log progress plus GPU, CPU, RAM, and storage behavior. API state `running` alone does not prove the experiment is healthy.
8. **Persist and stop.** Verify the latest required result/checkpoint is readable in persistent storage, then stop GPU billing. Elastic local data is not persistent after stop; a reuse cache may keep leftovers but is not storage. Pro local data remains while powered off but is not a backup.
9. **Retrieve and delete.** Confirm expected artifacts locally or in durable storage. Release/delete is separately previewed and confirmed; if retrieval is incomplete, keep the recoverable resource stopped.
10. **Learn.** Record the actual price, setup/transfer time, comparable workload throughput, memory peaks, and measured bottleneck. Update only the matching catalog profile before the next plan.

Do not silently alter seeds, split, model, precision semantics, batch semantics, or evaluation to fit a cheaper GPU. Bring that trade-off back to the researcher.

An Elastic `price_to` bounds allocation price, but the project has no background runtime budget watchdog. Pro create has no public max-price field; its documented snapshot price fields stay raw, so verify the allocated price in the console before a long run.
