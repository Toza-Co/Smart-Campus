import { useCallback, useEffect, useRef, useState } from "react";
import { motion, AnimatePresence, useReducedMotion } from "motion/react";
import {
  ArrowDown,
  History,
  MessageCircle,
  Plus,
  ShieldCheck,
  Sparkles,
  SquarePen,
  X,
} from "lucide-react";

import AssistantExperience from "./AssistantExperience";
import ChatMessage from "./ChatMessage";
import ChatInput from "./ChatInput";
import TypingIndicator from "./TypingIndicator";
import useAssistant from "../hooks/useAssistant";

/** How close to the end (px) still counts as "reading the latest message". */
const NEAR_BOTTOM = 96;

/** Focus the message field only where a keyboard is likely already in use. */
const prefersFieldFocus = () =>
  window.matchMedia?.("(pointer: fine)").matches ?? false;

export default function AssistantChat({ initialQuestion }) {
  const {
    messages,
    loading,
    history,
    sendMessage,
    stop,
    retry,
    newChat,
    openConversation,
  } = useAssistant();

  const scrollRef = useRef(null);
  const inputRef = useRef(null);
  const initialQuestionSent = useRef(false);
  const reduceMotion = useReducedMotion();

  // ---------- Conversation history (a drawer on phones) ----------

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
    if (prefersFieldFocus()) inputRef.current?.focus();
  };

  const showConversation = (conversation) => {
    setHistoryOpen(false);
    openConversation(conversation);
  };

  // ---------- Sending ----------

  // Sending always brings the conversation back to its end.
  const followRef = useRef(true);
  const send = useCallback(
    (text) => {
      followRef.current = true;
      sendMessage(text);
    },
    [sendMessage]
  );

  // Handle a suggested question coming from the dashboard.
  useEffect(() => {
    if (!initialQuestion || initialQuestionSent.current) return;

    initialQuestionSent.current = true;
    send(initialQuestion);
  }, [initialQuestion, send]);

  // ---------- Scrolling ----------

  // Follow the reply as it streams in, unless the reader has scrolled up to
  // read something earlier; then offer a button back to the latest message.
  const [atBottom, setAtBottom] = useState(true);

  const onScroll = () => {
    const box = scrollRef.current;
    if (!box) return;
    const near =
      box.scrollHeight - box.scrollTop - box.clientHeight < NEAR_BOTTOM;
    followRef.current = near;
    setAtBottom(near);
  };

  const scrollToEnd = useCallback(
    (smooth) => {
      const box = scrollRef.current;
      if (!box) return;
      box.scrollTo({
        top: box.scrollHeight,
        behavior: smooth && !reduceMotion ? "smooth" : "auto",
      });
    },
    [reduceMotion]
  );

  useEffect(() => {
    if (followRef.current) scrollToEnd(false);
  }, [messages, loading, scrollToEnd]);

  const jumpToLatest = () => {
    followRef.current = true;
    setAtBottom(true);
    scrollToEnd(true);
  };

  // ---------- What to show ----------

  const showWelcome = messages.length <= 1;

  // The welcome screen introduces the assistant, so its greeting bubble is not
  // repeated; while a reply has no text yet, the typing indicator stands in.
  const visibleMessages = messages.filter(
    (message) =>
      message.id !== "welcome" && !(message.pending && !message.content)
  );
  const waitingForText = messages.some(
    (message) => message.pending && !message.content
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
      className={`assistant-workspace${historyOpen ? " is-history-open" : ""}`}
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
        className="conversation-sidebar"
        aria-label="Conversations"
      >
        <div className="chat-sidebar__top">
          <div className="chat-sidebar__brand">
            <span className="chat-sidebar__logo">
              <Sparkles size={18} />
            </span>

            <span>
              <strong>Academic AI</strong>
              <small>Your study companion</small>
            </span>
          </div>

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
        </div>

        <button
          type="button"
          className="new-chat-button"
          onClick={startNewChat}
        >
          <Plus size={18} />
          New Conversation
        </button>

        <h4 className="chat-sidebar__heading">Recent Conversations</h4>

        <div className="chat-sidebar__list">
          {history.length === 0 ? (
            <div className="chat-sidebar__empty">
              <MessageCircle size={18} />
              <p>
                Your past conversations will appear here once you start a
                new one.
              </p>
            </div>
          ) : (
            history.map((conversation) => (
              <button
                type="button"
                key={conversation.id}
                className="history-item"
                onClick={() => showConversation(conversation)}
              >
                <MessageCircle size={16} />
                <span dir="auto">{conversation.title}</span>
              </button>
            ))
          )}
        </div>

        <div className="chat-sidebar__footer">
          <ShieldCheck size={16} />
          <span>
            Answers cite the university documents they come from. Check
            important decisions with your advisor.
          </span>
        </div>
      </aside>

      {/* Main chat content */}
      <section className="chat-panel" aria-label="NU Assistant chat">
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

        <div
          className={`chat-messages${showWelcome ? " is-empty" : ""}`}
          ref={scrollRef}
          onScroll={onScroll}
        >
          <div className="chat-thread">
            <AnimatePresence initial={false} mode="popLayout">
              {showWelcome && (
                <motion.div
                  key="assistant-welcome"
                  className="chat-welcome"
                  initial={reduceMotion ? false : { opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={
                    reduceMotion
                      ? { opacity: 0 }
                      : { opacity: 0, y: -12 }
                  }
                  transition={{ duration: 0.35 }}
                >
                  <AssistantExperience onAsk={loading ? undefined : send} />
                </motion.div>
              )}
            </AnimatePresence>

            <div className="chat-thread__messages">
              <AnimatePresence initial={false}>
                {visibleMessages.map((message) => (
                  <motion.div
                    key={message.id}
                    className="chat-thread__entry"
                    initial={reduceMotion ? false : { opacity: 0, y: 12 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0 }}
                    transition={{
                      duration: reduceMotion ? 0 : 0.25,
                      ease: "easeOut",
                    }}
                  >
                    <ChatMessage message={message} onRetry={retry} />
                  </motion.div>
                ))}
              </AnimatePresence>

              {loading && waitingForText && (
                <div className="chat-thread__entry">
                  <TypingIndicator />
                </div>
              )}
            </div>
          </div>
        </div>

        <p className="sr-only" role="status" aria-live="polite">
          {announcement}
        </p>

        <div className="chat-bottom">
          {!atBottom && !showWelcome && (
            <button type="button" className="chat-jump" onClick={jumpToLatest}>
              <ArrowDown size={16} />
              Latest
            </button>
          )}

          <div className="chat-composer">
            <ChatInput
              onSend={send}
              onStop={stop}
              busy={loading}
              inputRef={inputRef}
            />

            <p className="chat-disclaimer">
              <ShieldCheck size={13} />
              Answers are AI-generated and can be wrong. Verify academic
              decisions using official university sources.
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
