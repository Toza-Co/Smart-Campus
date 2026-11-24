export default function TypingIndicator() {
  return (
    <div
      className="xp-typing"
      role="status"
      aria-label="Assistant is typing"
    >
      <span />
      <span />
      <span />
      <span className="xp-typing__label">
        Assistant is thinking...
      </span>
    </div>
  );
}