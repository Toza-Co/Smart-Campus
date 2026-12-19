import { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence, useReducedMotion } from "motion/react";
import {
  Bot,
  Plus,
  MessageCircle,
  Sparkles,
  ShieldCheck,
  History,
  SquarePen,
  X,
} from "lucide-react";

import AssistantExperience from "./AssistantExperience";
import ChatMessage from "./ChatMessage";
import ChatInput from "./ChatInput";
import TypingIndicator from "./TypingIndicator";
import useAssistant from "../hooks/useAssistant";

export default function AssistantChat({ initialQuestion }) {
  const {
    messages,
    loading,
    history,
    sendMessage,
    newChat,
    openConversation,
  } = useAssistant();

  const bottomRef = useRef(null);
  const initialQuestionSent = useRef(false);
  const reduceMotion = useReducedMotion();

  // On phones the conversation list is a drawer over the chat.
  const [historyOpen, setHistoryOpen] = useState(false);
  const historyToggleRef = useRef(null);

  useEffect(() => {
    if (!historyOpen) return undefined;

    const onKeyDown = (event) => {
      if (event.key === "Escape") {
        setHistoryOpen(false);
        historyToggleRef.current?.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [historyOpen]);

  const startNewChat = () => {
    setHistoryOpen(false);
    newChat();
  };

  const showConversation = (conversation) => {
    setHistoryOpen(false);
    openConversation(conversation);
  };

  // Handle a suggested question coming from the dashboard.
  useEffect(() => {
    if (!initialQuestion || initialQuestionSent.current) return;

    initialQuestionSent.current = true;
    sendMessage(initialQuestion);
  }, [initialQuestion, sendMessage]);

  // Scroll to the latest message.
  useEffect(() => {
    if (messages.length > 1 || loading) {
      bottomRef.current?.scrollIntoView({
        behavior: reduceMotion ? "auto" : "smooth",
        block: "end",
      });
    }
  }, [messages, loading, reduceMotion]);

  const showWelcome = messages.length <= 1;

  // While a reply has no text yet, the typing indicator stands in for its bubble.
  const waitingForText = messages.some(
    (message) => message.pending && !message.content
  );
  const visibleMessages = messages.filter(
    (message) => !(message.pending && !message.content)
  );

  // Screen readers hear each finished reply once, not every streamed chunk.
  const lastMessage = messages[messages.length - 1];
  const announcement =
    messages.length > 1 &&
    lastMessage?.role === "assistant" &&
    !lastMessage.pending
      ? `NU Assistant: ${lastMessage.content}`
      : "";

  return (
    <div
      className={`assistant-workspace xp-chat-workspace${
        historyOpen ? " is-history-open" : ""
      }`}
    >
      <button
        type="button"
        className="chat-history-scrim"
        aria-label="Close conversation history"
        tabIndex={-1}
        onClick={() => setHistoryOpen(false)}
      />

      {/* Conversation history */}
      <aside
        id="conversation-history"
        className="conversation-sidebar xp-chat-sidebar"
        aria-label="Conversations"
      >
        <button
          type="button"
          className="chat-history-close"
          aria-label="Close conversation history"
          onClick={() => {
            setHistoryOpen(false);
            historyToggleRef.current?.focus();
          }}
        >
          <X size={20} />
        </button>

        <div className="xp-chat-sidebar__heading">
          <div className="xp-chat-sidebar__brand">
            <span className="xp-chat-sidebar__brand-icon">
              <BrainIcon />
            </span>

            <div>
              <strong>Academic AI</strong>
              <br/>
              <small>Your study companion</small>
            </div>
          </div>
        </div>
        <br/>
        <button
          type="button"
          className="new-chat-button xp-new-chat"
          onClick={startNewChat}
        >
          <Plus size={18} />
          New Conversation
        </button>
        <br/>
        <div className="xp-history-heading">
          <h4>Recent Conversations</h4>
        </div>

        <div className="xp-history-list">
          {history.length === 0 && (
            <div className="xp-empty-history">
              <MessageCircle size={22} />

              <p>No previous conversations yet.</p>

              <small>
                Start asking questions to explore your
                academic journey.
              </small>
            </div>
          )}

          {history.map((conversation) => (
            <button
              type="button"
              key={conversation.id}
              className="history-item xp-history-item"
              onClick={() => showConversation(conversation)}
            >
              <MessageCircle size={16} />

              <span>{conversation.title}</span>
            </button>
          ))}
        </div>

        <div className="xp-chat-sidebar__footer">
          <Sparkles size={17} />

          <div>
            <strong>Smarter academic planning</strong>
            <br/>
            <small>Powered by your future AI integration</small>
          </div>
        </div>
      </aside>

      {/* Main chat content */}
      <section className="chat-panel xp-chat-panel">
        <div className="chat-mobile-bar">
          <button
            type="button"
            ref={historyToggleRef}
            className="chat-mobile-bar__button"
            aria-controls="conversation-history"
            aria-expanded={historyOpen}
            onClick={() => setHistoryOpen((open) => !open)}
          >
            <History size={18} />
            History
          </button>

          <strong className="chat-mobile-bar__title">NU Assistant</strong>

          <button
            type="button"
            className="chat-mobile-bar__button"
            onClick={startNewChat}
          >
            <SquarePen size={17} />
            New
          </button>
        </div>

        <header className="chat-header xp-chat-header">
          <div className="xp-chat-header__identity">
            <div className="assistant-avatar xp-assistant-avatar">
              <Bot size={25} />
            </div>

            <div>
              <h2>NU Virtual Assistant</h2>
              <p>Personalized academic guidance</p>
            </div>
          </div>

          <span className="xp-chat-demo-status">
            <span className="xp-chat-demo-dot" />
            Demo Mode
          </span>

        </header>

        {/* Show the visual welcome section only
            when the conversation has not started. */}
        <div className="chat-messages xp-chat-messages">
          <AnimatePresence initial={false} mode="popLayout">
            {showWelcome && (
              <motion.div
                key="assistant-welcome"
                className="xp-chat-welcome"
                initial={
                  reduceMotion
                    ? false
                    : { opacity: 0, y: 20 }
                }
                animate={{ opacity: 1, y: 0 }}
                exit={
                  reduceMotion
                    ? { opacity: 0 }
                    : { opacity: 0, y: -12 }
                }
                transition={{ duration: 0.35 }}
              >
                <AssistantExperience
                  onAsk={loading ? undefined : sendMessage}
                />
              </motion.div>
            )}
          </AnimatePresence>

          {/* Existing message rendering, now animated */}
          <div className="xp-message-list">
            <AnimatePresence initial={false}>
              {visibleMessages.map((message) => (
                <motion.div
                  key={message.id}
                  layout={!reduceMotion}
                  className="xp-message-entry"
                  initial={
                    reduceMotion
                      ? false
                      : { opacity: 0, y: 14, scale: 0.985 }
                  }
                  animate={{
                    opacity: 1,
                    y: 0,
                    scale: 1,
                  }}
                  exit={{ opacity: 0 }}
                  transition={{
                    duration: reduceMotion ? 0 : 0.28,
                    ease: "easeOut",
                  }}
                >
                  <ChatMessage message={message} />
                </motion.div>
              ))}
            </AnimatePresence>

            {/* Animated thinking indicator */}
            <AnimatePresence>
              {loading && waitingForText && (
                <motion.div
                  key="assistant-typing"
                  initial={
                    reduceMotion
                      ? false
                      : { opacity: 0, y: 8 }
                  }
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0 }}
                  transition={{ duration: 0.2 }}
                  className="xp-message-entry"
                >
                  <TypingIndicator />
                </motion.div>
              )}
            </AnimatePresence>
          </div>

          <div ref={bottomRef} />
        </div>

        <p className="sr-only" role="status" aria-live="polite">
          {announcement}
        </p>

        {/* Message input remains functional */}
        <div className="chat-bottom xp-chat-bottom">
          <div className="xp-chat-input-shell">
            <ChatInput
              onSend={sendMessage}
              disabled={loading}
            />
          </div>

          <p className="chat-disclaimer xp-chat-disclaimer">
            <ShieldCheck size={14} />
            Answers are AI-generated and can be wrong. Verify
            academic decisions using official university sources.
          </p>
        </div>
      </section>
    </div>
  );
}
// Small reusable sidebar brand icon.
function BrainIcon() {
  return <Sparkles size={21} />;
}
