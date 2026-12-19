import { Fragment } from "react";

/**
 * Renders an assistant reply written in light Markdown: paragraphs, line
 * breaks, headings, bullet and numbered lists, **bold**, *italic*, `code`,
 * and citation markers such as [1] or [1, 2].
 *
 * It builds React elements and never injects HTML, so a reply cannot add
 * markup to the page. Unfinished syntax (common while a reply streams in)
 * simply shows as text until it is complete.
 *
 * Every block gets dir="auto", so Arabic paragraphs read right-to-left and
 * English ones left-to-right, even inside one reply.
 */

const HEADING = /^\s{0,3}(#{1,6})\s+(.*)$/;
const BULLET = /^\s{0,3}[-*•]\s+(.*)$/;
const NUMBERED = /^\s{0,3}(\d{1,3})[.)]\s+(.*)$/;
const INLINE =
  /(\*\*[^*\n]+?\*\*|__[^_\n]+?__|`[^`\n]+`|\[\d{1,3}(?:\s*[,،]\s*\d{1,3})*\]|\*(?![\s*])[^*\n]*?[^\s*]\*)/g;

function parseBlocks(text) {
  const blocks = [];
  let paragraph = [];
  let list = null;

  const flushParagraph = () => {
    if (paragraph.length) blocks.push({ type: "p", lines: paragraph });
    paragraph = [];
  };
  const flushList = () => {
    if (list) blocks.push(list);
    list = null;
  };

  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) {
      flushParagraph();
      flushList();
      continue;
    }

    const heading = line.match(HEADING);
    const bullet = line.match(BULLET);
    const numbered = line.match(NUMBERED);

    if (heading) {
      flushParagraph();
      flushList();
      blocks.push({ type: "h", text: heading[2] });
    } else if (bullet || numbered) {
      flushParagraph();
      const type = bullet ? "ul" : "ol";
      if (list?.type !== type) {
        flushList();
        list = { type, start: numbered ? Number(numbered[1]) : 1, items: [] };
      }
      list.items.push(bullet ? bullet[1] : numbered[2]);
    } else if (list && /^\s{2,}\S/.test(line)) {
      // An indented line continues the previous list item.
      list.items[list.items.length - 1] += ` ${line.trim()}`;
    } else {
      flushList();
      paragraph.push(line);
    }
  }

  flushParagraph();
  flushList();
  return blocks;
}

function renderInline(text, onCite) {
  const parts = text.split(INLINE);

  return parts.map((part, index) => {
    if (!part) return null;

    if (
      (part.startsWith("**") && part.endsWith("**")) ||
      (part.startsWith("__") && part.endsWith("__"))
    ) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }

    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }

    if (/^\[\d/.test(part)) {
      const numbers = part.slice(1, -1).split(/\s*[,،]\s*/).map(Number);
      return (
        <Fragment key={index}>
          {numbers.map((number) =>
            onCite ? (
              <button
                key={number}
                type="button"
                className="chat-cite"
                onClick={() => onCite(number)}
                aria-label={`Source ${number}`}
              >
                {number}
              </button>
            ) : (
              <sup key={number} className="chat-cite">
                {number}
              </sup>
            )
          )}
        </Fragment>
      );
    }

    if (part.length > 2 && part.startsWith("*") && part.endsWith("*")) {
      return <em key={index}>{part.slice(1, -1)}</em>;
    }

    return <Fragment key={index}>{part}</Fragment>;
  });
}

export default function MessageText({ text, onCite }) {
  const blocks = parseBlocks(text || "");

  return blocks.map((block, index) => {
    if (block.type === "h") {
      return (
        <p key={index} className="chat-md-heading" dir="auto">
          {renderInline(block.text, onCite)}
        </p>
      );
    }

    if (block.type === "ul" || block.type === "ol") {
      const List = block.type;
      return (
        <List
          key={index}
          dir="auto"
          start={block.type === "ol" && block.start !== 1 ? block.start : undefined}
        >
          {block.items.map((item, itemIndex) => (
            <li key={itemIndex}>{renderInline(item, onCite)}</li>
          ))}
        </List>
      );
    }

    return (
      <p key={index} dir="auto">
        {block.lines.map((line, lineIndex) => (
          <Fragment key={lineIndex}>
            {lineIndex > 0 && <br />}
            {renderInline(line, onCite)}
          </Fragment>
        ))}
      </p>
    );
  });
}
