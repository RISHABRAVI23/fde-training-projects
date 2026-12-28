// Model output is untrusted input, like anything typed by a stranger.
import Markdown, { type Components } from "react-markdown";

const components: Components = {
  // Loading an image tells its server something: the address alone can carry private text out.
  // So no image is ever loaded. We show that there was one.
  img: ({ alt }) => <span className="blocked">[image not loaded: {alt || "no description"}]</span>,

  // A link sends nothing until it is clicked, so show where it really goes first.
  a: ({ href, children }) => {
    const host = hostOf(href);
    if (host === null) return <span>{children}</span>;
    return (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children} <span className="host">({host})</span>
      </a>
    );
  },
};

function hostOf(href: string | undefined): string | null {
  if (!href || !URL.canParse(href)) return null;
  const url = new URL(href);
  return url.protocol === "https:" || url.protocol === "http:" ? url.host : null;
}

// react-markdown builds React elements and never uses dangerouslySetInnerHTML. Without the
// rehype-raw plugin, which must not be added here, raw HTML stays visible text.
export function SafeMarkdown({ text }: { text: string }) {
  return <Markdown components={components}>{text}</Markdown>;
}
