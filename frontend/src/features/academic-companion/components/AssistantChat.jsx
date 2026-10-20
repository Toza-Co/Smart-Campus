import { useState } from "react";
import { useEffect, useRef } from "react";
import { Bot, Plus, MessageCircle } from "lucide-react";

import ChatMessage from "./ChatMessage";
import ChatInput from "./ChatInput";
import useAssistant from "../hooks/useAssistant";

const suggestions = [
  "Which courses should I take next semester?",
  "How can I improve my GPA?",
  "What internship forms do I need?",
  "Can I change my course section?",
];

export default function AssistantChat({ initialQuestion }) {
  const {
    messages,
    loading,
    history,
    sendMessage,
    newChat,
    openConversation,
  } = useAssistant()
  const initialQuestionSent = useRef(false);

useEffect(() => {
  if (!initialQuestion || initialQuestionSent.current) return;

  initialQuestionSent.current = true;
  sendMessage(initialQuestion);
}, [initialQuestion, sendMessage]);

  const bottomRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({
      behavior: "smooth",
    });
  }, [messages, loading]);

  return (
    <div className="assistant-workspace">
      <aside className="conversation-sidebar">
        <button className="new-chat-button" onClick={newChat}>
          <Plus size={18} />
          New Conversation
        </button>

        <h4>Recent Conversations</h4>

        {history.length === 0 && (
          <p className="muted small-text">
            Your previous demo conversations will appear here.
          </p>
        )}

        {history.map((conversation) => (
          <button
            key={conversation.id}
            className="history-item"
            onClick={() => openConversation(conversation)}
          >
            <MessageCircle size={16} />
            <span>{conversation.title}</span>
          </button>
        ))}
      </aside>

      <section className="chat-panel">
        <header className="chat-header">
          <div className="assistant-avatar">
            <Bot size={25} />
          </div>

          <div>
            <h2>NU Virtual Assistant</h2>
            <p>Academic guidance · Interactive demo</p>
          </div>

          <span className="status-indicator">Demo Mode</span>
        </header>

        <div className="chat-messages">
          {messages.map((message) => (
            <ChatMessage key={message.id} message={message} />
          ))}

          {messages.length === 1 && (
            <div className="suggestion-section">
              <h3>What can I help you with?</h3>

              <div className="suggestion-grid">
                {suggestions.map((suggestion) => (
                  <button
                    key={suggestion}
                    onClick={() => sendMessage(suggestion)}
                    disabled={loading}
                    className="suggestion-card"
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          )}

          {loading && (
            <div className="typing-indicator">
              <span />
              <span />
              <span />
              <small>Assistant is responding...</small>
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        <div className="chat-bottom">
          <ChatInput onSend={sendMessage} disabled={loading} />

          <p className="chat-disclaimer">
            Prototype responses are simulated. Verify academic decisions
            using official university sources.
          </p>
        </div>
      </section>
    </div>
  );
}