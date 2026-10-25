// OpenCode 1.18.31 clamps requests to 32,000 before chat.params runs.
// Honor declared model capacity, with optional agent and operator ceilings.
export function applyOutputBudget(
  model: { limit: { output: number } },
  params: { maxOutputTokens?: number; options: Record<string, unknown> },
  runtimeCeiling?: string,
) {
  const requested =
    params.options.outputTokenBudget ??
    (model.limit.output > 0 ? model.limit.output : undefined);
  delete params.options.outputTokenBudget;
  if (requested === undefined) return;
  if (!Number.isSafeInteger(requested) || Number(requested) < 1)
    throw new Error("outputTokenBudget must be a positive integer");
  const ceiling =
    runtimeCeiling === undefined ? Infinity : Number(runtimeCeiling);
  if (
    runtimeCeiling !== undefined &&
    (!Number.isSafeInteger(ceiling) || ceiling < 1)
  )
    throw new Error("Invalid OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX");
  params.maxOutputTokens = Math.min(
    Number(requested),
    model.limit.output > 0 ? model.limit.output : Infinity,
    ceiling,
  );
}
