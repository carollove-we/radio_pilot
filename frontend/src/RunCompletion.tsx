export type CompletionPolicy = "auto" | "eof" | "window_close";

export function RunCompletion({ value, disabled, onChange }: {
  value: CompletionPolicy;
  disabled: boolean;
  onChange: (value: CompletionPolicy) => void;
}) {
  return (
    <label>
      Completion
      <select value={value} disabled={disabled}
        onChange={(event) => onChange(event.target.value as CompletionPolicy)}>
        <option value="auto">Auto (graph lifecycle)</option>
        <option value="eof">Finish at EOF</option>
        <option value="window_close">Keep GUI open until closed or Stop</option>
      </select>
    </label>
  );
}
