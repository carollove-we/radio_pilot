import {
  useLayoutEffect,
  useRef,
  type CSSProperties,
  type ReactNode,
} from "react";

export function Composer({
  value,
  onChange,
  onSubmit,
  label,
  disabled = false,
  sendLabel = "Send",
  children,
  running = false,
  stopping = false,
  stopDisabled = false,
  onStop,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  label: string;
  disabled?: boolean;
  sendLabel?: string;
  children?: ReactNode;
  running?: boolean;
  stopping?: boolean;
  stopDisabled?: boolean;
  onStop?: () => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const element = input.current;
    if (!element) return;
    const resize = () => {
      element.style.height = "auto";
      element.style.height =
        Math.min(Math.max(element.scrollHeight, 30), 260) + "px";
    };
    resize();
    if (typeof ResizeObserver === "undefined") return;
    let width = element.clientWidth;
    const observer = new ResizeObserver(() => {
      if (width !== element.clientWidth) {
        width = element.clientWidth;
        resize();
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [value]);
  const submit = () => {
    if (value.trim() && !disabled && !running) onSubmit();
  };
  return (
    <form
      className="composer chat-composer"
      style={
        {
          "--composer-width": Math.min(860, 560 + value.length * 0.7) + "px",
        } as CSSProperties
      }
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <textarea
        ref={input}
        rows={1}
        aria-label={label}
        value={value}
        placeholder="Ask about a signal, an idea, or a flowgraph…"
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (
            event.key === "Enter" &&
            !event.shiftKey &&
            !event.nativeEvent.isComposing &&
            event.nativeEvent.keyCode !== 229
          ) {
            event.preventDefault();
            submit();
          }
        }}
      />
      <div className="chat-composer-actions">
        <div>{children}</div>
        {running && onStop ? (
          <button
            className="primary send-button stop-button"
            type="button"
            aria-label={stopping ? "Stopping Agent…" : "Stop Agent"}
            title={stopping ? "Stopping Agent…" : "Stop Agent"}
            disabled={stopping || stopDisabled}
            onClick={onStop}
          >
            <span className="stop-icon" aria-hidden="true" />
          </button>
        ) : (
          <button
            className="primary send-button"
            aria-label={sendLabel}
            disabled={!value.trim() || disabled}
            type="submit"
          >
            <span aria-hidden="true">↑</span>
          </button>
        )}
      </div>
    </form>
  );
}
