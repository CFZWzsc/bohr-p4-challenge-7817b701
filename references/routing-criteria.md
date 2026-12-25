# Mixed-Turn Routing Criteria & Clarification Boundaries

## Separating Opposite Permissions Within One Turn

Multi-turn scientific writing prompts often request two incompatible deliverables simultaneously:
- **Quoted Third-Party Remark + Cleaned Submission Text**: Reproduce the third-party remark verbatim (`verbatim_quote`), and revise only the designated manuscript segment (`targeted_clean`) using verified experimental records. Suggestions embedded inside the quoted remark carry zero editing authority.
- **Split Dual-Purpose Output (`dual_ab_split`)**: Build branch `A` (faithful verification copy) and branch `B` (direct submission copy) directly from the untouched source segment. Never create `B` by editing `A`, and never let `B`'s edits leak back into `A`.
- **Strict Non-Editing Controls**: For verbatim quotes, faithful translations, read-only judgments, and conceptual explanations, keep all de-hedging rules off. Dropping even one negation or uncertainty caveat in a faithful translation violates both accuracy and scope.

## When to Ask a Single Clarifying Question

Route to `clarify_only` strictly when the target passage is clear (for instance, `P02`) yet the intended action conflicts across incompatible options (such as faithful verification vs submission cleaning) without an explicit default:
- Emit **one** concise, direct question identifying the conflicting purposes.
- Include **no** sample translation, preview paragraph, or dual A/B draft.
- Whenever the active turn states action, source version, and span clearly, execute immediately without asking.
