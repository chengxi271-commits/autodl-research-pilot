# AutoDL API boundaries

Checked against official AutoDL documentation on 2026-08-28.

## Common rules

- API host: `https://api.autodl.com`
- Developer token: raw `Authorization` header, without `Bearer`
- Business success: response field `code` equals `Success`
- Wallet and Elastic price integers: divide by 1000 for CNY only where that endpoint specifies the unit

Official sources:

- [Common API](https://www.autodl.com/docs/common_api/)
- [Container Instance Pro API](https://www.autodl.com/docs/instance_pro_api/)
- [Elastic Deployment API](https://www.autodl.com/docs/esd_api_doc/)
- [Billing](https://api.autodl.com/docs/price/)

## Personal or enterprise verified: Pro instances

The public Pro API requires personal real-name or enterprise verification. It covers create, snapshot, status, list, power on, power off, release, image save, and private image list. API creation is pay-as-you-go and currently accepts one to four GPUs with 0–500 GB system-disk expansion. Power-on supports GPU mode. A `start_command` failure does not make instance startup fail and does not automatically stop billing.

The public API does not expose a general pre-rental Pro price catalog, ordinary market machine list, package purchase, resize, migration, max-price field, or billing cap. A Pro snapshot exposes raw `payg_price` and `origin_pay_price` fields after allocation, but the current endpoint documentation does not state their unit. The client preserves those values without fabricating a CNY conversion. A personal-account pre-rental comparison therefore uses a fresh console quote, and the price remains unlocked until the operator verifies the allocated instance in the console.

Official documentation describes snapshot/status as GET requests with a JSON body; that remains the client default.

## Enterprise: elastic deployment

Enterprise-verified elastic deployment supports region/GPU/CUDA/CPU/memory/price filters and a regional stock endpoint. The stock response reports idle and total cards by model. The documentation explicitly warns that two idle cards may be on different hosts.

Elastic `Job`/`Container` workloads can express a maximum accepted price, but the stock response is not a per-machine quote. The v0.2 live planner generates a single-GPU `Container`, uses `price_to` as the conservative modeled hourly rate, and bounds the project budget by documented cash plus voucher balance. Containers are ephemeral; results must reach persistent storage before the command finishes. Do not treat a five-second shutdown hook as a large checkpoint upload window.

## Billing and storage

Pay-as-you-go GPU billing begins when an instance powers on and ends when it powers off; it is not based on GPU utilization. Time is measured to the second and the minimum charge is ¥0.01. Release deletes the instance, and important results should be retrieved before release. Expansion storage and file storage can have separate billing rules and may continue after GPU power-off. Wallet and Elastic price fields are converted only where the official endpoint documents milli-CNY; Pro snapshot prices stay raw.
