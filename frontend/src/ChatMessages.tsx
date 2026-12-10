import { useState, type FormEvent, type RefObject } from "react";
import type { Conversation, Message, Question } from "./types";
function QuestionPoll({
  question,
  busy,
  onAnswer,
}: {
  question: Question;
  busy: boolean;
  onAnswer: (answer: string) => Promise<void>;
}) {
  const [selected, setSelected] = useState<string[]>([]),
    [freeText, setFreeText] = useState("");
  const answer = [...selected, freeText.trim()].filter(Boolean).join("; ");
  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (answer && !busy) await onAnswer(answer);
  }
  return (
    <article className="message assistant question-message">
      <span>Ассистент</span>
      <form
        className="question-poll chat-questions"
        aria-label="Уточняющий вопрос"
        onSubmit={(event) => void submit(event)}
      >
        <h2>{question.question}</h2>
        {question.related_evidence && (
          <blockquote>{question.related_evidence}</blockquote>
        )}
        {question.options.length > 0 && (
          <>
            <small>Можно выбрать несколько вариантов</small>
            <div className="poll-options">
              {question.options.map((option) => (
                <button
                  type="button"
                  key={option}
                  aria-pressed={selected.includes(option)}
                  className={
                    "question-option" +
                    (selected.includes(option) ? " chosen" : "")
                  }
                  disabled={busy}
                  onClick={() =>
                    setSelected((items) =>
                      items.includes(option)
                        ? items.filter((item) => item !== option)
                        : [...items, option],
                    )
                  }
                >
                  <span className="poll-check" aria-hidden="true">
                    {selected.includes(option) ? "✓" : ""}
                  </span>
                  {option}
                </button>
              ))}
            </div>
          </>
        )}
        <label>
          Свой ответ
          <input
            maxLength={1200}
            placeholder="Напишите ответ или дополните выбранные варианты"
            value={freeText}
            disabled={busy}
            onChange={(event) => setFreeText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void submit();
              }
            }}
          />
        </label>
        <div className="poll-actions">
          <button disabled={busy || !answer}>Ответить</button>
          <small>Можно также написать сообщение ниже</small>
        </div>
      </form>
    </article>
  );
}
function MessageBody({ message }: { message: Message }) {
  let text = message.content;
  const answers = [...(message.metadata.answers || [])];
  // Questions appear as separate chat polls. Older replies may also contain a numbered list.
  if (message.role === "assistant" && message.metadata.questions?.length) {
    const numbered = text.search(/(?:^|\n|\s)(?:1[.)]|1\\\.)\s/);
    if (numbered >= 0)
      text = text
        .slice(0, numbered)
        .replace(
          /(?:Уточните|Требуется уточнить|Требуются уточнения)\s*:?\s*$/i,
          "",
        )
        .trim();
    for (const question of message.metadata.questions)
      text = text.replace(question.question, "").trim();
    // A model may paraphrase the poll in its introductory message. Show the
    // acknowledgement once and keep the question in its interactive card.
    text = text
      .split(/(?<=[.!?])\s+/)
      .filter((sentence) => !sentence.trim().endsWith("?"))
      .join(" ")
      .trim();
  }
  if (message.role === "user" && !answers.length) {
    const lines: string[] = [];
    for (const line of text.split("\n")) {
      const match = line.match(/^(.+?\?)\s*Ответ:\s*(.*)$/);
      if (match) answers.push({ question: match[1], answer: match[2] });
      else lines.push(line);
    }
    text = lines
      .filter((line) => !answers.some((a) => a.answer.trim() === line.trim()))
      .join("\n")
      .trim();
  }
  return (
    <>
      {answers.length > 0 && (
        <dl className="answered-questions">
          {answers.map((a, i) => (
            <div key={a.id || i}>
              <dt>{a.question}</dt>
              <dd>{a.answer}</dd>
            </div>
          ))}
        </dl>
      )}
      {text && <p>{text}</p>}
    </>
  );
}
type Props = {
  conversation: Conversation | null;
  busy: boolean;
  sending: boolean;
  status: string;
  chatEnd: RefObject<HTMLDivElement | null>;
  onRetry: (jobId: string) => void;
  onAnswer: (answer: { id: string; answer: string }) => Promise<void>;
};
export default function ChatMessages({
  conversation,
  busy,
  sending,
  status,
  chatEnd,
  onRetry,
  onAnswer,
}: Props) {
  const question = conversation?.messages.at(-1)?.metadata.questions?.[0];
  return (
    <div className="messages">
      {!conversation && (
        <p className="landing-copy">
          Опишите процесс целиком или начните с контекста. Ассистент задаст
          вопросы, а диаграмма появится по мере уточнения.
        </p>
      )}
      {conversation?.messages.map((m) => (
        <article key={m.id} className={"message " + m.role}>
          <span>{m.role === "user" ? "Вы" : "Ассистент"}</span>
          <MessageBody message={m} />
        </article>
      ))}
      {(sending || conversation?.active_job_id) && (
        <div className="generation-progress" role="status" aria-live="polite">
          <span className="generation-pulse" aria-hidden="true" />
          <span>{status || "Ассистент строит диаграмму…"}</span>
        </div>
      )}
      {conversation?.messages.at(-1)?.metadata.error?.retryable && !busy && (
        <button
          onClick={() =>
            onRetry(conversation.messages.at(-1)!.metadata.job_id!)
          }
        >
          Повторить попытку генерации
        </button>
      )}
      {question && !busy && (
        <QuestionPoll
          key={conversation!.messages.at(-1)!.id + ":" + question.id}
          question={question}
          busy={busy}
          onAnswer={(answer) => onAnswer({ id: question.id, answer })}
        />
      )}
      <div ref={chatEnd} />
    </div>
  );
}
