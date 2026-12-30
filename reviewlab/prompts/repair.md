## Fix the class, at the cause
- Edit where the fault was made, so that every caller and input in the class is served, not only
  the one the test uses. If a listed sibling finding has the same cause, fix it there too.
- Prefer making a valid input work over refusing it. For input that really is bad, follow the
  policy the code already has nearby.
Use only the supplied diff. Do not edit tests, fixtures, CI files, or settings. Never claim to have run tests.
