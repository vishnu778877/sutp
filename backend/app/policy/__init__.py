"""Posting Policy module: the business rules for what gets posted to carriers, kept in one place.

See README.md in this folder. The rules are data (an ordered list edited in the app, with "Build with AI"); this package
is the engine that runs them. The rest of the application calls it at three points only:
  1. enrich.enrich_new_load        after AI extraction: customer recognition, profile defaults, 'fill' rules
  2. services.validation           when the Truckstop payload is built: rate / public / note / block rules
  3. orchestrator._policy_rules    before automatic posting: review / warning rules, including AI conditions
With the module switched off (policy.enabled = false) none of these change anything.

This package imports nothing at load time so that services.rules can import policy.defaults without a cycle."""
