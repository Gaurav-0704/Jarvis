/** The code-written budget line a plan reply ends with (core
 * ``plan_cost.BUDGET_PREFIX``). */
export const BUDGET_PREFIX = 'Model budget:';

/** An answer and its budget line apart: the line is shown as a small
 * quiet detail, not as part of the answer (#628, #621). */
export function splitBudget(body: string): { text: string; budget: string | null } {
  const at = body.lastIndexOf(`\n${BUDGET_PREFIX}`);
  if (at < 0) return { text: body, budget: null };
  const budget = body.slice(at + 1);
  if (budget.includes('\n')) return { text: body, budget: null }; // only a last line
  return { text: body.slice(0, at).trimEnd(), budget };
}
