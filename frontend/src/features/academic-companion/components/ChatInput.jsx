import { useState } from "react";
import { SendHorizontal } from "lucide-react";

export default function ChatInput({ onSend, disabled }) {
  const [text, setText] = useState("");

  function handleSubmit(event) {
    event.preventDefault();

    if (!text.trim() || disabled) return;

    onSend(text);
    setText("");
  }

  return (
    <form className="chat-input-container" onSubmit={handleSubmit}>
      <textarea
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            handleSubmit(event);
          }
        }}
        placeholder="Ask about courses, GPA, internships..."
        rows={2}
        aria-label="Your message"
      />

      <button
        type="submit"
        className="chat-send-button"
        disabled={disabled || !text.trim()}
        aria-label="Send message"
      >
        <SendHorizontal size={20} />
      </button>
    </form>
  );
}