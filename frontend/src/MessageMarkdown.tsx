import { memo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

const components: Components = {
  a: ({ node: _node, ...props }) =>
    props.href ? (
      <a {...props} target="_blank" rel="noopener noreferrer" />
    ) : (
      <span>{props.children}</span>
    ),
  table: ({ node: _node, ...props }) => (
    <div className="markdown-table" tabIndex={0} aria-label="Scrollable table">
      <table {...props} />
    </div>
  ),
  pre: ({ node: _node, ...props }) => <pre {...props} tabIndex={0} />,
};
const remarkPlugins = [remarkGfm];

export const MessageMarkdown = memo(function MessageMarkdown({
  children,
}: {
  children: string;
}) {
  return (
    <div className="markdown-body">
      <Markdown remarkPlugins={remarkPlugins} components={components} skipHtml>
        {children}
      </Markdown>
    </div>
  );
});
