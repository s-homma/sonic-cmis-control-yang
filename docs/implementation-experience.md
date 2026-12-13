# Implementation experience with Revision 04

This record covers the mock, Raspberry Pi SONiC component tests and virtual EEPROM runs. See the executed cases and their environments in [test results](test-results.md).

| Observation | Consequence |
|---|---|
| The pinned Platform API returned True when a two-byte request carried a one-byte buffer. The resulting second byte retained its old value. | Check decoded length before I/O. Where the register has verified safe read semantics, read back under the same lock. This is an implementation-specific API issue. |
| A delayed synchronous write reached the virtual file after the service returned an I/O timeout. | Keep the lease closed after an uncertain effect and require return of control. A client timeout cannot support a blind retry. |
| Failure to restore bank 1 occurred after bank 0 was already restored. | Treat restoration as a page-level ownership transition. Block both banks, retry the administrative return and verify the entire defined restore plan. |
| In the Redis integration, a lost EXEC response left a committed write-allowlist entry. | Treat configured and effective access separately internally. Verify datastore state and suspend the retained lease. Require return and fresh delegation. |
| Sysrepo affects control twice, at provisional preparation and final notification. Mock and emulated adapter tests demonstrated return followed by abort. | Restrict compensation to explicitly writable bytes on the same insertion. Separate an event timeout from a final datastore decision. |
| Two logical names can refer to one physical module. | Serialize and track ownership by physical slot and insertion. Keep the remote grant scoped to the interface through which it was authorized. |

The Pi compatibility container verified that a probe inside xcvrd was denied on both delegated banks while temperature updates continued. The xcvrd demo also verified bank 1 restoration failure and retry. Independent NETCONF and RESTCONF runs returned verified write values and restored both banks. Live restart recovery, full protocol fault equivalence and lane-level behavior remain open.
