
All the base images and versions are vendor agnostic, they should not reference AWS, GCP, Azure or any cloud provider.

A minimal task queue is provided mirroring neorc, but minimalist.

Task delivery would be replaced by SQS or redis, those should be different adapters behind a common ABC port in both the worker and the queue service.

