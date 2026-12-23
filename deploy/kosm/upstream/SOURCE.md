# Upstream installation source

The YAML in this directory comes from the Kosm installation at
[30d2d118](https://github.com/markmelix/kosm/tree/30d2d1183680857c40695fc6b18f058d033ebc67).
Homelab renders it offline. Octal modes use equivalent decimal values and
regular expressions use plain scalars and empty group strings use double quotes to match Homelab YAML lint rules. When upgrading, refresh both installation
directories from the same commit that published the controller and API images,
then update the image digests in the parent overlay.

The Git build schema and build-record RBAC come from Kosm
[c95aa4d2](https://github.com/markmelix/kosm/tree/c95aa4d25e63abf7d861808aa4e25fc9004b1618).
The service schema retains Homelab's PostgreSQL transition rule.
