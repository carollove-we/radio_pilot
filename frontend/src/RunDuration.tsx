export function RunDuration({
  disabled,
  invalid,
  onChange,
}: {
  disabled: boolean;
  invalid: boolean;
  onChange: (seconds: number | null | undefined) => void;
}) {
  return (
    <label>
      Run duration (seconds)
      <input
        type="number"
        step="any"
        placeholder="Until completion or Stop"
        disabled={disabled}
        aria-invalid={invalid}
        onChange={(event) => {
          const input = event.currentTarget;
          const seconds = input.valueAsNumber;
          if (input.validity.badInput) onChange(undefined);
          else if (input.value === "") onChange(null);
          else onChange(Number.isFinite(seconds) && seconds > 0 ? seconds : undefined);
        }}
      />
      {invalid && <small className="error">Enter a positive duration in seconds.</small>}
    </label>
  );
}
