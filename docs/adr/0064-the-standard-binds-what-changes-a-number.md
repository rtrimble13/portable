# ADR 0064 — The standard binds what changes a number or prevents a false claim; what presents a report to someone else is out of scope

- **Status:** Accepted (2026-12-07)
- **Date:** 2026-12-07
- **Issue:** #64, which replaces #37
- **Governs:** `docs/gips-standard.md` §0, §6.E, §6.H, §6.I, `PORT-GIPS-J01`, `J02`, §8
- **Relates:** [ADR 0052](0052-one-page-summary.md) (a one-page summary with no
  generated disclosure block), the roadmap's "Things deliberately not planned"

## Context

`docs/gips-standard.md` restates the 2020 GIPS standards as `PORT-GIPS-xxx`
requirements, each with an obligation and a test. It was written before the
2026-11-12 review closed composites, report disclosures and retirement-account
rules as not planned (issues 33, 34, 37): `portable` has one portfolio and
one reader, the owner, and is used to plan trades and cross-check a custodian,
not to present performance to anyone.

A good part of the standard exists to protect a *different* reader: a
prospective client, an oversight body or a verifier. It sets what a report
must contain and disclose (§6.H, §6.I), how a composite is kept (§6.E), and
how a material error is defined and redistributed to everyone who received
the report (`J01`, `J02`). Every one of those is still an obligation in the
document, so it still asks for a `DisclosureEngine`, a `report_issue` table,
and a materiality policy that nobody will read.

The rest of the standard protects the number itself: how a holding is
valued, how a flow is classified, how a return is linked and labelled, how
risk is measured, what a benchmark may be. Those make `portable`'s figures
right whoever reads them, and are why the document exists.

§13 requires an ADR when a change to a requirement changes an implementation
obligation. Removing the obligation to build a disclosure block and report
reissue is such a change.

## Decision

1. **A requirement is in force when it changes a number or prevents a false
   claim.** It is out of scope when it governs only what a report presents
   to a reader other than the owner.
2. **A new profile, OUT**, joins CORE and EXT in §0. An out-of-scope
   requirement is kept in place, with its reasoning, and never renumbered; it
   is marked OUT in its heading or its section, and §8 gives the reason.
   Nothing more is built for it. What was already built for it stays, and
   so do its tests: they test code that exists, and nothing is removed by
   this decision.
3. **The line is drawn requirement by requirement, not by section.** #64
   proposed §6.H and §6.I out of scope whole. Four of their requirements
   change a number or prevent a false claim, so they stay in force:
   - `H02`: a partial first or last year is labelled partial and is not
     annualized (the number);
   - `H04`: every return carries its method, basis and period (`CLAUDE.md`
     requires it);
   - `H06`: a track record is never linked across a period in which nothing
     was held (the number);
   - `H08` and `I11`: supplemental and theoretical results are labelled so,
     and theoretical ones are never linked (the false claim; `po` rests on
     `I11` and `J04`).

   `I16`, the disclosure that a three-year standard deviation is absent, is
   in force as `F02`, which already requires it.
4. **Out of scope:** §6.E, composites, all ten; `H01`, `H03`, `H05`, `H07`;
   every disclosure in §6.I except `I11` and `I16`; and `J01` and `J02`,
   materiality and report reissue. `H01`, `H03` and `H05` are built (`pert
   periods`, `pert summary`) and stay built.
5. **All three return bases are kept** (the owner, 2026-12-07). For a
   self-managed portfolio, net-of-external-costs-only equals gross-of-fees,
   and `pert` already shows the two once, labelled, when they coincide
   (`gross_equals_net_of_external_costs_only`, as `D01` asks). Keeping the
   basis costs no column. Dropping it would cost a breaking change to every
   `pert` schema that lists bases, and would have to be undone the day an
   external manager's fee is recorded. No output changes.

## Consequences

- §8 states, per area and per requirement, in scope or out, and why. No
  test or lint rule is removed, for a requirement in force or out of it.
- `report_issue` and the `materiality_*` settings stay in the schema, unused,
  as the roadmap already records; removing them would be a migration for no
  user. `CLAUDE.md` invariant 6 cites `J06`, determinism as evidence, where
  it cited `J01`.
- If `portable` ever presents performance to someone other than the owner,
  the OUT requirements are the place to start, with their reasoning intact.
  That would be a new ADR, not a quiet reversal of this one.

## Alternatives considered

- **Delete the out-of-scope requirements.** Rejected by #64 itself: the
  reasoning is worth keeping, identifiers are never reused (§13), and the
  standard is also the record of what was considered.
- **Out of scope by whole section**, as #64 first proposed. Rejected for the
  four requirements in Decision 3: each guards a number or a claim, and
  marking it out would invite the plausible wrong number this repository
  exists to prevent.
