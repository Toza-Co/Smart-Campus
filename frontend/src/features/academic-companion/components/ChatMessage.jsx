import { Bot, UserRound } from "lucide-react";

/** A source is a real link only when it points to another page. */
const isExternalLink = (url) => /^https?:\/\//i.test(url || "");

export default function ChatMessage({ message }) {
  const isAssistant = message.role === "assistant";

  return (
    <div
      className={`chat-message ${
        isAssistant ? "assistant-message" : "user-message"
      }`}
    >
      <div className="message-avatar" aria-hidden="true">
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
          <div className="message-sources" aria-label="Sources">
            {message.sources.map((source, index) =>
              isExternalLink(source.url) ? (
                <a
                  key={`${source.url}-${index}`}
                  href={source.url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {source.title}
                </a>
              ) : (
                // Citations from the university documents have no web page.
                <span key={`${source.url}-${index}`}>{source.title}</span>
              )
            )}
          </div>
        )}
      </div>
    </div>
  );
}
