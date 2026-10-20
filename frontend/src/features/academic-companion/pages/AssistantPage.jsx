import { useLocation, useNavigate } from "react-router-dom";
import { useEffect, useRef } from "react";

import AssistantChat from "../components/AssistantChat";

export default function AssistantPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const question = location.state?.suggestedQuestion;
  const initialQuestion = useRef(question);

  useEffect(() => {
    if (question) {
      navigate(location.pathname, {
        replace: true,
        state: null,
      });
    }
  }, [question, navigate, location.pathname]);

  return (
    <div className="academic-page assistant-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">AI ACADEMIC SUPPORT</p>
          <h1>Ask NU Assistant</h1>
          <p>Explore academic questions through an interactive demo.</p>
        </div>
      </div>

      <AssistantChat initialQuestion={initialQuestion.current} />
    </div>
  );
}