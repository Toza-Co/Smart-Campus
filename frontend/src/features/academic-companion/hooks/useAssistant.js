import { useState } from "react";
import { getAssistantResponse } from "../services/assistantApi";

const welcomeMessage = {
  id: "welcome",
  role: "assistant",
  content:
    "Hello! I'm your NU Academic Companion. Ask me about course planning, GPA scenarios, internships, or academic deadlines.",
};

export default function useAssistant() {
  const [messages, setMessages] = useState([welcomeMessage]);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState([]);
  const [sessionId, setSessionId] = useState(null);

  async function sendMessage(text) {
    const content = text.trim();

    if (!content || loading) return;

    const userMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content,
    };

    const assistantId = crypto.randomUUID();

    setMessages((previous) => [
      ...previous,
      userMessage,
      { id: assistantId, role: "assistant", content: "", pending: true },
    ]);
    setLoading(true);

    const updateAssistant = (patch) =>
      setMessages((previous) =>
        previous.map((message) =>
          message.id === assistantId ? { ...message, ...patch } : message
        )
      );

    try {
      const response = await getAssistantResponse(content, {
        sessionId,
        // Live token streaming: grow the assistant bubble as chunks arrive.
        onToken: (_delta, fullText) => updateAssistant({ content: fullText }),
      });

      if (response.sessionId) {
        setSessionId(response.sessionId);
      }

      updateAssistant({
        content: response.content,
        sources: response.sources,
        pending: false,
      });
    } catch (error) {
      updateAssistant({
        content:
          error?.code === "network_error"
            ? error.message
            : error?.message
              ? `Sorry, I couldn't answer: ${error.message}`
              : "Something went wrong. Please try again.",
        pending: false,
      });
    } finally {
      setLoading(false);
    }
  }

  function newChat() {
    if (messages.length > 1) {
      setHistory((previous) => [
        {
          id: crypto.randomUUID(),
          sessionId,
          title:
            messages.find((message) => message.role === "user")
              ?.content.slice(0, 35) || "Conversation",
          messages,
        },
        ...previous,
      ]);
    }

    setSessionId(null);
    setMessages([welcomeMessage]);
  }

  function openConversation(conversation) {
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
    newChat,
    openConversation,
  };
}
