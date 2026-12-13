# CMIS Control YANG PoC

- Follow the repository designs in `docs/`. Record actual test results and open issues in `docs/progress.md`.
- Use the mock for Level 1. Restrict Level 4 writes to the verified virtual EEPROM in isolated test environments. Writes to physical transceivers are prohibited.
- Keep protocol encoding at the northbound boundary. Pass bytes to the Python service.
- Run the unit suite before reporting Level 1 completion.
