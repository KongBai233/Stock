const isFiniteTokenCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);

export function resolveTotalTokens(usage: Record<string, number> | null | undefined): number | null {
  if (!usage) return null;
  if (isFiniteTokenCount(usage.totalTokens)) {
    return usage.totalTokens;
  }
  const input = isFiniteTokenCount(usage.inputTokens)
    ? usage.inputTokens
    : isFiniteTokenCount(usage.promptTokens)
      ? usage.promptTokens
      : null;
  const output = isFiniteTokenCount(usage.outputTokens)
    ? usage.outputTokens
    : isFiniteTokenCount(usage.completionTokens)
      ? usage.completionTokens
      : null;
  if (input === null && output === null) {
    return null;
  }
  return (input ?? 0) + (output ?? 0);
}

export function formatUsageTokens(usage: Record<string, number> | null | undefined): string {
  const total = resolveTotalTokens(usage);
  return total === null ? '--' : `${total} tokens`;
}
