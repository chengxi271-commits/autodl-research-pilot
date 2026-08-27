# AutoDL API boundaries

Checked against official AutoDL documentation on 2026-08-27.

## Common rules

- API host: `https://api.autodl.com`
- Developer token: raw `Authorization` header, without `Bearer`
- Business success: response field `code` equals `Success`
- Wallet and documented price integers: divide by 1000 for CNY where the endpoint specifies that unit

Official sources:

- [Common API](https://www.autodl.com/docs/common_api/)
- [Container Instance Pro API](https://www.autodl.com/docs/instance_pro_api/)
- [Elastic Deployment API](https://www.autodl.com/docs/esd_api_doc/)
- [Billing](https://api.autodl.com/docs/price/)

## Personal or enterprise verified: Pro instances

The public Pro API requires personal real-name or enterprise verification. It covers create, snapshot, status, list, power on, power off, release, image save, and private image list. API creation is pay-as-you-go and currently accepts one to four GPUs with 0–500 GB system-disk expansion. Power-on supports GPU mode. A `start_command` failure does not make instance startup fail and does not automatically stop billing.

The public API does not expose a general pre-rental Pro price catalog, ordinary market machine list, package purchase, resize, migration, max-price field, or billing cap. A Pro snapshot exposes the actual discounted hourly price only after allocation. Therefore a personal-account pre-rental comparison must label its quote as configured or historical; only a human-confirmed current quote may pass the project's execution gate, and it remains unlocked until snapshot verification.

Official documentation describes snapshot/status as GET requests with a JSON body. Some live community observations report query-parameter behavior. The client makes this transport style configurable so an API drift fix does not change scheduler semantics.

## Enterprise: elastic deployment

Enterprise-verified elastic deployment supports region/GPU/CUDA/CPU/memory/price filters and a regional stock endpoint. The stock response reports idle and total cards by model. The documentation explicitly warns that two idle cards may be on different hosts.

Elastic `Job`/`Container` workloads can express a maximum accepted price, but the stock response is not a per-machine quote. Containers are ephemeral; results must reach persistent storage before the command finishes. Do not treat a five-second shutdown hook as a large checkpoint upload window.

## Billing and storage

Pay-as-you-go GPU billing begins when an instance powers on and ends when it powers off; it is not based on GPU utilization. Time is measured to the second and the minimum charge is ¥0.01. Release deletes the instance, and important results should be retrieved before release. Expansion storage and file storage can have separate billing rules and may continue after GPU power-off. Wallet and documented snapshot price integers use milli-CNY; the client adds explicit CNY fields while preserving raw values.
