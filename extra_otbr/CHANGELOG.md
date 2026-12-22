# Changelog

## Unreleased

- `router_name` names a radio's border router on Home Assistant's Thread page, for example *Garden house #1A2B* instead of *Home Assistant OpenThread Border Router #1A2B*.

## 1.0.0

First release, built on the official OpenThread Border Router app 3.5.0.

- One OpenThread border router for each extra Thread radio, next to the official app's, in the same Thread network.
- Each border router is added to Home Assistant by itself, with Home Assistant's preferred Thread network. When its radio is removed, its entry is removed too.
- Each border router has its own firewall chains and firewall address lists, so the official app's stay untouched.
- The official app's border router stays the Backbone Border Router.
- The FRITZ!Box USB Bridge's web UI can fill in the list of radios.
