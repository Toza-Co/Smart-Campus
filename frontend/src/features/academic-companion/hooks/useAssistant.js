import { useState } from "react";
import { getAssistantResponse } from "../services/assistantApi";

const welcomeMessage = {
  id: "welcome",
  role: "assistant",
  content:
    "Hello! I'm your NU Academic Companion demo. Ask me about course planning, GPA scenarios, internships, or academic deadlines.",
  demo: true,
};

export default function useAssistant() {
  const [messages, setMessages] = useState([welcomeMessage]);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState([]);

  async function sendMessage(text) {
    const content = text.trim();

    if (!content || loading) return;

    const userMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content,
    };

    setMessages((previous) => [...previous, userMessage]);
    setLoading(true);

    try {
      const response = await getAssistantResponse(content);

      setMessages((previous) => [
        ...previous,
        {
          ...response,
          id: crypto.randomUUID(),
        },
      ]);
    } catch {
      setMessages((previous) => [
        ...previous,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: "Something went wrong. Please try again.",
          demo: true,
        },
      ]);
    } finally {
      setLoading(false);
    }
  }

  function newChat() {
    if (messages.length > 1) {
      setHistory((previous) => [
        {
          id: crypto.randomUUID(),
          title:
            messages.find((message) => message.role === "user")
              ?.content.slice(0, 35) || "Conversation",
          messages,
        },
        ...previous,
      ]);
    }

    setMessages([welcomeMessage]);
  }

  function openConversation(conversation) {
    setMessages(conversation.messages);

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