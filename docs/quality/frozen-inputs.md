# SPI source ownership

The temporary pre-bundle SPI snapshot was retired after image activation. The
worker, frontend and broker use the same digest-pinned image. No source hash
manifest, symlink or path exception exempts SPI from first-party checks.

Edit `services/spi/backend` and `services/spi/frontend`. Run the [release tests](../../services/spi/README.md)
and compare the rendered workloads against the pinned GitOps configuration.
Historical checkpoint references describe the previous source layout only.
