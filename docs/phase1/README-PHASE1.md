# EVAQ Phase 1 – Calculation integrity

What is in this folder

- `VERIFICATION-MATRIX.md` – each defect: test, expected result, before, after, status.
- `CHANGELOG-PHASE1.md` – technical change log by module.
- `phase1_cases.py` – runs every defect case and the demo plant against a backend
  folder and writes JSON: `python phase1_cases.py <backend folder> <out.json>`.

How to run the Phase 1 app

```
./run.sh            # as before: builds the frontend and starts the server
```

or backend only:

```
cd backend
pip install -r requirements-dev.txt
python -m pytest -q          # 70 tests
python -m uvicorn evaq.main:app --port 8000
```

## Known limits and open points

1. **Connection check now covers start points and muster points** (closed in
   engine 1.1.1). A muster point drawn exactly on a segment (within 0.05 m) is
   taken as joined there and is not compared. The check looks at the muster
   point of the chosen route; other muster points are not compared.
2. **Thresholds are judgement values**: 10 m / 25 % for the connection check,
   0.05 m for zone crossings. They are settings and should be reviewed by the
   engineering lead.
3. **Queue space is not modelled.** Waiting persons do not take up space or
   block a walkway; capacity is applied only at link entry and doors.
4. **Leading-person effect**: the speed–density relation is applied to the
   average density of a whole walkway, so in a crowded walkway the first
   person also slows a little. In the 100-person door case this gives 135.4 s
   against a hand check of 134.6 s. Converged within 0.1 s for time steps from
   1.0 to 0.02 s.
5. **Demo Rev B finding**: segment R2 runs 1.8 m into obstacle "New skid
   K-102" and is now excluded. R2 leads only to the dead end J6, so no route
   changes, but the drawing should be checked.
6. **Not validation.** The regression tests check the program against
   hand-calculable cases. They do not show that the model predicts real
   evacuations, and they do not demonstrate compliance with ISO 20414,
   NIST TN 1822 or any other standard. Comparison with experimental data and
   an independent review would be needed for that.
7. The other reviewer's own test file was not available, so equivalent tests
   were written from their descriptions.
