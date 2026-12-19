import { useLayoutEffect, useRef, useState } from "react";
import { SendHorizontal, Square } from "lucide-react";

const MAX_HEIGHT = 168; // about six lines, then the field scrolls

export default function ChatInput({ onSend, onStop, busy, inputRef }) {
  const [text, setText] = useState("");
  const ownRef = useRef(null);
  const fieldRef = inputRef || ownRef;

  // Grow with the text, up to MAX_HEIGHT.
  useLayoutEffect(() => {
    const field = fieldRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, MAX_HEIGHT)}px`;
  }, [text, fieldRef]);

  function handleSubmit(event) {
    event.preventDefault();

    if (busy) {
      onStop?.();
      return;
    }

    if (!text.trim()) return;

    onSend(text);
    setText("");
  }

  const canSend = text.trim().length > 0;

  return (
    <form className="chat-input-container" onSubmit={handleSubmit}>
      <textarea
        ref={fieldRef}
        value={text}
        dir="auto"
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          // Enter sends, Shift+Enter adds a line. Keyboards that compose
          // characters (IME) use Enter to confirm a word, so leave that alone.
          if (
            event.key === "Enter" &&
            !event.shiftKey &&
            !event.nativeEvent.isComposing
          ) {
            event.preventDefault();
            if (!busy && canSend) handleSubmit(event);
          }
        }}
        placeholder="Ask about courses, GPA, internships..."
        rows={1}
        enterKeyHint="send"
        aria-label="Your message"
      />

      {busy ? (
        <button
          type="submit"
          className="chat-send-button is-stop"
          aria-label="Stop reply"
          title="Stop"
        >
          <Square size={15} fill="currentColor" />
        </button>
      ) : (
        <button
          type="submit"
          className="chat-send-button"
          disabled={!canSend}
          aria-label="Send message"
          title="Send"
        >
          <SendHorizontal size={19} />
        </button>
      )}
    </form>
  );
}
