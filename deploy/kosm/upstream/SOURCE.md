# Upstream installation source

The YAML in this directory comes from the Kosm installation at
[842ca457](https://github.com/markmelix/kosm/tree/842ca457b3b6ec1ee87cf554801e69b2e9518a12).
Homelab renders it offline. Octal modes use equivalent decimal values and
regular expressions use plain scalars and empty group strings use double quotes to match Homelab YAML lint rules. When upgrading, refresh both installation
directories from the same commit that published the controller and API images,
then update the image digests in the parent overlay.
