import { Bot, UserRound } from "lucide-react";

export default function ChatMessage({ message }) {
  const isAssistant = message.role === "assistant";

  return (
    <div
      className={`chat-message ${
        isAssistant ? "assistant-message" : "user-message"
      }`}
    >
      <div className="message-avatar">
        {isAssistant ? <Bot size={20} /> : <UserRound size={20} />}
      </div>

      <div className="message-content">
        <div className="message-author">
          {isAssistant ? "NU Assistant" : "You"}
          {message.demo && <span className="demo-label">Demo</span>}
        </div>

        <div className="message-bubble">
          {message.content}
        </div>

        {message.sources?.length > 0 && (
          <div className="message-sources">
            {message.sources.map((source) => (
              <a
                key={source.url}
                href={source.url}
                target="_blank"
                rel="noopener noreferrer"
              >
                {source.title}
              </a>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}