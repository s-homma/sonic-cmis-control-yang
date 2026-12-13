# Proposed YANG constraint experiments

Design draft, 2026-12-13. These experiments describe candidate changes for a later revision. pyang 2.7.1 accepted temporary copies with the candidate constraints. Instance validation and protocol behavior remain open. The original modules remain the runtime contract.

| Experiment | Candidate change | Compatibility and validation |
|---|---|---|
| CDB delegation | Restrict the write-list page key to ranges equivalent to 0–158 and 176–255. | Syntax-level rejection replaces a governance rejection for new clients. Check every value 159–175 and neighbors 158 and 176. Preserve the implementation's separate region policy. |
| Read size | Restrict size to 1–128 while preserving the default of 1. | Check omitted size, 0, 1, 128 and 129. A value previously accepted by schema may now fail before dispatch. |
| Binary size | Apply length 1–128 to the binary data type. | Check decoded byte counts and lexical Base64 constraints using both servers. |
| Read boundaries | Use XPath arithmetic over numeric offset and effective size to keep a read within 0–127 or 128–255. | Verify defaults participate in validation. Cover 127/128, 255/256 and single-byte transfers at both endpoints. |
| Lower write and binary crossing | Give the write offset an Upper Memory range. Define the length-to-end check in operation semantics. | XPath string-length on the lexical binary value is not a decoded byte count. Validate crossing in the service and compare error outcomes across clients. |
| Error equivalence | Specify shared operation outcomes for RPC and Action. Preserve protocol-level errors for rejected requests. | Test existing clients that parse status, including omission of post-write-value when verification was unavailable. |

When preparing an experimental module, keep it outside the active schema search path. Validate with pyang and exercise positive and negative instances in each server before updating the draft feedback.


Run the syntax experiment with the pinned dependency directory. The script removes its temporary module copies when it exits.

```sh
python3 scripts/check_constraint_experiment.py --deps /path/to/pinned/deps
```
