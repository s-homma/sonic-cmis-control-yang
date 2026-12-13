# Draft implementation status

Prepared 2026-12-13 for [Revision 04 §8](https://datatracker.ietf.org/doc/html/draft-hi-ccamp-cmis-control-yang-04#section-8) using [RFC 7942](https://www.rfc-editor.org/rfc/rfc7942.html).

| Field | Entry |
|---|---|
| Organization | TBD |
| Implementation name | SONiC CMIS Control YANG PoC |
| Description | Prototype of YANG-governed CMIS register access, including vendor-page delegation and return. |
| Maturity level | Prototype |
| Coverage | Governance nodes and register RPCs from ietf-cmis-control and ietf-cmis-control-rpc. In the ARM64 compatibility environment, both NETCONF and RESTCONF verified write, read-back and restoration on writable virtual EEPROM. Both protocols also verified direct `cmis-page/value/value-data` configuration at offset 128, size 2, on both banks of B0h. A test probe inside xcvrd verified write suppression during delegation while DOM monitoring continued. [Direct edit results](test-results.md#direct-datastore-register-edit-checkpoint) |
| Version compatibility | Draft Revision 04, schema revision 2026-07-12. SONiC 202605 component pins are listed in [source analysis](upstream-analysis.md). |
| Licensing | TBD for project code. Extracted IETF module notices are retained. |
| Implementation experience | [Observed behavior](implementation-experience.md) and [requirements coverage](requirements-matrix.md). |
| Contact and public implementation URL | TBD |
| Last updated | 2026-12-13 |
| Known limitations | Direct datastore edits cover one virtual page and a limited register range. Remaining work includes full fault acceptance, other datastore ranges and metadata, Primitive, Action, Monitor and standard intervention notifications. Full VS, physical optics and lane-level management remain outside verified coverage. |
