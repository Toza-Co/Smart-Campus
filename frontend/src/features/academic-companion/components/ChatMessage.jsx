import { useEffect, useRef, useState } from "react";
import { Bot, Check, Copy, FileText, Link2, RotateCcw } from "lucide-react";

import MessageText from "./MessageText";

/** A source is a real link only when it points to another page. */
const isExternalLink = (url) => /^https?:\/\//i.test(url || "");

/** "[2] bylaws.pdf · Art. 5 (p. 3)" → { number: 2, label: "bylaws.pdf · Art. 5 (p. 3)" } */
function splitSource(source, index) {
  const match = /^\[(\d+)\]\s*(.*)$/.exec(source.title || "");
  return match
    ? { number: Number(match[1]), label: match[2] }
    : { number: index + 1, label: source.title || source.url };
}

/** The reply as plain text, for copying. */
function toPlainText(text) {
  return (text || "")
    .replace(/\*\*([^*\n]+)\*\*/g, "$1")
    .replace(/__([^_\n]+)__/g, "$1")
    .replace(/`([^`\n]+)`/g, "$1")
    .replace(/^\s{0,3}#{1,6}\s+/gm, "");
}

/** Copies text, also on plain-http pages where the Clipboard API is missing. */
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }

  const field = document.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");
  field.style.position = "fixed";
  field.style.opacity = "0";
  document.body.appendChild(field);
  field.select();
  document.execCommand("copy");
  field.remove();
}

export default function ChatMessage({ message, onRetry }) {
  const isAssistant = message.role === "assistant";
  const [copied, setCopied] = useState(false);
  const [highlighted, setHighlighted] = useState(null);
  const sourcesRef = useRef(null);

  useEffect(() => {
    if (!copied) return undefined;
    const timer = setTimeout(() => setCopied(false), 1800);
    return () => clearTimeout(timer);
  }, [copied]);

  useEffect(() => {
    if (highlighted === null) return undefined;
    const timer = setTimeout(() => setHighlighted(null), 1600);
    return () => clearTimeout(timer);
  }, [highlighted]);

  if (!isAssistant) {
    return (
      <div className="chat-message user-message">
        <span className="sr-only">You said:</span>
        <div className="message-bubble" dir="auto">
          {message.content}
        </div>
      </div>
    );
  }

  const sources = (message.sources || []).map((source, index) => ({
    ...source,
    ...splitSource(source, index),
  }));
  const finished = !message.pending && message.content;

  // A citation in the text points at its source chip below the reply.
  const showSource = (number) => {
    if (!sources.some((source) => source.number === number)) return;
    setHighlighted(number);
    sourcesRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  const copy = async () => {
    try {
      await copyText(toPlainText(message.content));
      setCopied(true);
    } catch {
      /* copying is a convenience; ignore failures */
    }
  };

  return (
    <div
      className={`chat-message assistant-message${
        message.error ? " is-error" : ""
      }${message.pending ? " is-streaming" : ""}`}
    >
      <div className="message-avatar" aria-hidden="true">
        <Bot size={18} />
      </div>

      <div className="message-content">
        <div className="message-author">
          NU Assistant
          {message.demo && <span className="demo-label">Demo</span>}
        </div>

        <div className="message-bubble">
          <MessageText
            text={message.content}
            onCite={sources.length ? showSource : undefined}
          />
        </div>

        {sources.length > 0 && (
          <div className="message-sources" ref={sourcesRef}>
            <span className="message-sources__label">Sources</span>

            <ul>
              {sources.map((source, index) => {
                const Icon = isExternalLink(source.url) ? Link2 : FileText;
                const body = (
                  <>
                    <span className="message-source__number">
                      {source.number}
                    </span>
                    <Icon size={13} aria-hidden="true" />
                    <span className="message-source__label" dir="auto">
                      {source.label}
                    </span>
                  </>
                );

                return (
                  <li
                    key={`${source.url}-${index}`}
                    className={`message-source${
                      highlighted === source.number ? " is-highlighted" : ""
                    }`}
                  >
                    {isExternalLink(source.url) ? (
                      <a
                        href={source.url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {body}
                      </a>
                    ) : (
                      // Citations from the university documents have no web page.
                      <span>{body}</span>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {finished && message.id !== "welcome" && (
          <div className="message-actions">
            {message.error && onRetry ? (
              <button type="button" onClick={() => onRetry(message.id)}>
                <RotateCcw size={14} />
                Try again
              </button>
            ) : (
              <button
                type="button"
                onClick={copy}
                aria-label={copied ? "Copied" : "Copy reply"}
              >
                {copied ? <Check size={14} /> : <Copy size={14} />}
                {copied ? "Copied" : "Copy"}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
