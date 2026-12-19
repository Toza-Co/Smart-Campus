import { useCallback, useEffect, useRef, useState } from "react";
import { getAssistantResponse } from "../services/assistantApi";

// crypto.randomUUID only exists on https and localhost pages; a phone opening
// the dev site at http://<computer-ip> has neither.
let fallbackId = 0;
const newId = () =>
  globalThis.crypto?.randomUUID?.() ??
  `msg-${Date.now().toString(36)}-${(fallbackId += 1)}`;

const welcomeMessage = {
  id: "welcome",
  role: "assistant",
  content:
    "Hello! I'm your NU Academic Companion. Ask me about course planning, GPA scenarios, internships, or academic deadlines.",
};

const STOPPED_TEXT = "Reply stopped.";

/** Marks an unfinished reply as stopped, keeping any text that already arrived. */
function settlePending(messages) {
  return messages.map((message) =>
    message.pending
      ? { ...message, content: message.content || STOPPED_TEXT, pending: false }
      : message
  );
}

export default function useAssistant() {
  const [messages, setMessages] = useState([welcomeMessage]);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState([]);
  const [sessionId, setSessionId] = useState(null);

  // The reply being received. Replacing or clearing it stops that reply from
  // writing into whatever conversation is open now.
  const activeRequest = useRef(null);
  const unmountTimer = useRef(null);

  const stopActiveRequest = useCallback(() => {
    activeRequest.current?.abort();
    activeRequest.current = null;
    setLoading(false);
  }, []);

  // Stop the reply when the chat is closed. The abort is deferred one tick so
  // React's development double-mount (StrictMode) does not cancel it.
  useEffect(() => {
    clearTimeout(unmountTimer.current);
    return () => {
      unmountTimer.current = setTimeout(() => {
        activeRequest.current?.abort();
        activeRequest.current = null;
      });
    };
  }, []);

  const sendMessage = useCallback(
    async (text) => {
      const content = text.trim();

      if (!content || activeRequest.current) return;

      const controller = new AbortController();
      activeRequest.current = controller;
      const isCurrent = () => activeRequest.current === controller;

      const userMessage = {
        id: newId(),
        role: "user",
        content,
      };

      const assistantId = newId();

      setMessages((previous) => [
        ...previous,
        userMessage,
        { id: assistantId, role: "assistant", content: "", pending: true },
      ]);
      setLoading(true);

      const updateAssistant = (patch) => {
        if (!isCurrent()) return;
        setMessages((previous) =>
          previous.map((message) =>
            message.id === assistantId ? { ...message, ...patch } : message
          )
        );
      };

      try {
        const response = await getAssistantResponse(content, {
          sessionId,
          signal: controller.signal,
          // Live token streaming: grow the assistant bubble as chunks arrive.
          onToken: (_delta, fullText) => updateAssistant({ content: fullText }),
        });

        if (!isCurrent()) return;

        if (response.sessionId) {
          setSessionId(response.sessionId);
        }

        updateAssistant({
          content: response.content,
          sources: response.sources,
          pending: false,
        });
      } catch (error) {
        if (error?.name === "AbortError" || !isCurrent()) return;

        updateAssistant({
          error: true,
          content:
            error?.code === "network_error"
              ? error.message
              : error?.message
                ? `Sorry, I couldn't answer: ${error.message}`
                : "Something went wrong. Please try again.",
          pending: false,
        });
      } finally {
        if (isCurrent()) {
          activeRequest.current = null;
          setLoading(false);
        }
      }
    },
    [sessionId]
  );

  // Moves the open conversation into "Recent Conversations" (if it has any turns).
  function archiveCurrent() {
    if (messages.length <= 1) return;

    setHistory((previous) => [
      {
        id: newId(),
        sessionId,
        title:
          messages.find((message) => message.role === "user")
            ?.content.slice(0, 35) || "Conversation",
        messages: settlePending(messages),
      },
      ...previous,
    ]);
  }

  /** Stops the reply being received, keeping whatever text already arrived. */
  const stop = useCallback(() => {
    if (!activeRequest.current) return;
    stopActiveRequest();
    setMessages((previous) => settlePending(previous));
  }, [stopActiveRequest]);

  /** Asks again the question that a failed reply belongs to. */
  const retry = useCallback(
    (assistantMessageId) => {
      if (activeRequest.current) return;

      const index = messages.findIndex(
        (message) => message.id === assistantMessageId
      );
      const question = messages[index - 1];
      if (index < 1 || question?.role !== "user") return;

      setMessages((previous) =>
        previous.filter(
          (message) =>
            message.id !== assistantMessageId && message.id !== question.id
        )
      );
      sendMessage(question.content);
    },
    [messages, sendMessage]
  );

  function newChat() {
    stopActiveRequest();
    archiveCurrent();
    setSessionId(null);
    setMessages([welcomeMessage]);
  }

  function openConversation(conversation) {
    stopActiveRequest();
    archiveCurrent();

    setMessages(conversation.messages);
    setSessionId(conversation.sessionId || null);

    setHistory((previous) =>
      previous.filter((item) => item.id !== conversation.id)
    );
  }

  return {
    messages,
    loading,
    history,
    sendMessage,
    stop,
    retry,
    newChat,
    openConversation,
  };
}
