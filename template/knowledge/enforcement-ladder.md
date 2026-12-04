# Enforcement ladder

A rule written as prose only guides an agent; it can be skipped. A rule that a
tool checks cannot be skipped. When the same correction is needed twice, move
it up this ladder instead of writing the sentence again.

1. **Architecture**: one owner per piece of state, one supported way to do a
   task, old patterns deleted so nobody copies them.
2. **Types and checks**: make the bad state unrepresentable; otherwise a lint,
   test, CI step or hook whose error names the correct alternative.
3. **Behaviour tests**: fail when behaviour breaks, not when internals change.
4. **Skills and docs**: judgment calls only. Nothing enforces them.

Hooks check mechanical facts (author string, trailer, command name, path,
forbidden token), never judgment. Show a new check failing on the real past
mistake before trusting it, then delete the prose rule it replaces.

| Rule | Status | Next rung |
| --- | --- | --- |
| Commits use the project identity | prose | pre-commit hook on author |
