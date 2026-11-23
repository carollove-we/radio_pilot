import { Fragment, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { api, taskPath } from "./api";
import { useWorkspace } from "./store";
import type { State } from "./types";

type Recent = { task_id: string; title: string };
type Page = { projects: Recent[]; next_before: string | null };
type Action = {
  project: Recent;
  action: "rename" | "archive" | "restore" | "delete";
  title?: string;
};

export function Sidebar({
  open,
  active,
  onClose,
  onNew,
  onOpen,
  onRemoved,
  pending,
}: {
  open: boolean;
  active: string;
  onClose: () => void;
  onNew: () => void;
  onOpen?: (project: Recent) => void;
  onRemoved?: (id: string) => void;
  pending: boolean;
}) {
  const client = useQueryClient();
  const [section, setSection] = useState<"recent" | "archived" | null>(
    "recent",
  );
  const [menu, setMenu] = useState<{
    project: Recent;
    left: number;
    top: number;
  } | null>(null);
  const [dialog, setDialog] = useState<Action | null>(null);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<Error | null>(null);
  const menuElement = useRef<HTMLDivElement>(null);
  const current = useQuery<State>({
    queryKey: ["task", active],
    queryFn: () => api<State>(taskPath(active)),
    enabled: false,
  });
  const conversation = current.data?.designs?.conversation_id ?? active;
  const recent = useInfiniteQuery({
    queryKey: ["projects", section ?? "recent"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const query = new URLSearchParams({ limit: "25" });
      if (section === "archived") query.set("archived", "true");
      if (pageParam) query.set("before", pageParam);
      const result = await api<Page | Recent[]>("/projects?" + query);
      return Array.isArray(result)
        ? { projects: result, next_before: null }
        : result;
    },
    getNextPageParam: (page) => page.next_before ?? undefined,
    enabled: open && section !== null,
  });
  const projects = [
    ...new Map(
      recent.data?.pages
        .flatMap((page) => page.projects)
        .map((project) => [project.task_id, project]),
    ).values(),
  ];
  const change = useMutation({
    mutationFn: ({ project, action, title }: Action) =>
      action === "delete"
        ? api("/projects/" + project.task_id, "DELETE")
        : api(
            "/projects/" + project.task_id,
            "PATCH",
            action === "rename"
              ? { title: title?.trim() }
              : { archived: action === "archive" },
          ),
    onSuccess: (_, action) => {
      setMenu(null);
      setDialog(null);
      setError(null);
      if (action.action === "delete" || action.action === "archive")
        onRemoved?.(action.project.task_id);
      if (action.action === "rename")
        client.setQueriesData<State>({ queryKey: ["task"] }, (state) => {
          if (!state) return state;
          if (state.project.task_id === action.project.task_id)
            return {
              ...state,
              project: { ...state.project, title: action.title!.trim() },
            };
          if (state.designs?.conversation_id === action.project.task_id)
            return {
              ...state,
              project: {
                ...state.project,
                conversation_title: action.title!.trim(),
              },
            };
          return state;
        });
      void client.invalidateQueries({ queryKey: ["projects"] });
      if (action.action === "delete") {
        client.removeQueries({
          queryKey: ["task"],
          predicate: (query) =>
            query.queryKey[1] === action.project.task_id ||
            (query.state.data as State | undefined)?.designs
              ?.conversation_id === action.project.task_id,
        });
      } else void client.invalidateQueries({ queryKey: ["task"] });
    },
    onError: setError,
  });
  useEffect(() => {
    const dismiss = (event: PointerEvent) => {
      const target = event.target as HTMLElement;
      if (
        !menuElement.current?.contains(target) &&
        !target.closest(".conversation-options")
      )
        setMenu(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenu(null);
        setDialog(null);
      }
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, []);
  useEffect(() => {
    if (!open) setMenu(null);
  }, [open]);
  const newConversation = () => {
    onNew();
    if (window.innerWidth < 900) onClose();
  };
  const loadMore = () => {
    if (recent.hasNextPage && !recent.isFetchingNextPage)
      void recent.fetchNextPage();
  };
  const prompt = (action: "rename" | "delete") => {
    if (!menu) return;
    setDialog({ project: menu.project, action });
    setTitle(menu.project.title);
    setMenu(null);
  };
  return (
    <>
      {open && (
        <button
          className="sidebar-scrim"
          aria-label="Close conversation sidebar"
          onClick={onClose}
        />
      )}
      <aside
        className={"conversation-sidebar" + (open ? " open" : "")}
        aria-label="Conversation sidebar"
        inert={!open}
      >
        <div className="sidebar-heading">
          <button
            className="sidebar-brand"
            disabled={pending}
            onClick={newConversation}
          >
            RadioPilot
          </button>
          <button
            className="icon-button"
            aria-label="Close sidebar"
            onClick={onClose}
          >
            ☰
          </button>
        </div>
        <button
          className="new-conversation"
          disabled={pending}
          onClick={newConversation}
        >
          <span aria-hidden="true">＋</span> New conversation
        </button>
        {error && (
          <p className="error" role="alert">
            {error.message}
            <button
              aria-label="Dismiss conversation error"
              onClick={() => setError(null)}
            >
              ×
            </button>
          </p>
        )}
        <div className="conversation-groups">
          {(["archived", "recent"] as const).map((group) => (
            <Fragment key={group}>
              <button
                className="recent-toggle"
                aria-expanded={section === group}
                aria-controls={group + "-conversations"}
                onClick={() => {
                  setSection(section === group ? null : group);
                  setMenu(null);
                }}
              >
                {group === "archived" ? "Archived" : "Recent"}
                <span aria-hidden="true">{section === group ? "⌄" : "›"}</span>
              </button>
              {section === group && (
                <nav
                  id={group + "-conversations"}
                  className="recent-conversations"
                  aria-label={
                    group === "archived"
                      ? "Archived conversations"
                      : "Recent conversations"
                  }
                  onScroll={(event) => {
                    const list = event.currentTarget;
                    if (
                      !recent.error &&
                      list.scrollHeight - list.scrollTop - list.clientHeight <
                        100
                    )
                      loadMore();
                  }}
                >
                  {recent.isPending && (
                    <p className="muted">Loading conversations…</p>
                  )}
                  {recent.error && <p role="alert">{recent.error.message}</p>}
                  {projects.map((project) => (
                    <div className="conversation-row" key={project.task_id}>
                      <a
                        href={"#" + project.task_id}
                        aria-current={
                          project.task_id === conversation ? "page" : undefined
                        }
                        title={project.title}
                        onClick={() => {
                          useWorkspace.getState().setTab("Agent");
                          onOpen?.(project);
                          if (window.innerWidth < 900) onClose();
                        }}
                      >
                        {project.title || "New conversation"}
                      </a>
                      <button
                        className="conversation-options"
                        aria-label={
                          "Options for " + (project.title || "New conversation")
                        }
                        aria-haspopup="menu"
                        aria-expanded={
                          menu?.project.task_id === project.task_id
                        }
                        onClick={(event) => {
                          const rect =
                            event.currentTarget.getBoundingClientRect();
                          setMenu(
                            menu?.project.task_id === project.task_id
                              ? null
                              : {
                                  project,
                                  left: Math.max(
                                    8,
                                    Math.min(
                                      rect.right - 185,
                                      innerWidth - 193,
                                    ),
                                  ),
                                  top: Math.max(
                                    8,
                                    Math.min(
                                      rect.bottom + 5,
                                      innerHeight - 155,
                                    ),
                                  ),
                                },
                          );
                        }}
                      >
                        ⋯
                      </button>
                    </div>
                  ))}
                  {!recent.isPending && !projects.length && !recent.error && (
                    <p className="muted">
                      {group === "archived"
                        ? "No archived conversations."
                        : "Your conversations will appear here."}
                    </p>
                  )}
                  {recent.hasNextPage && (
                    <button
                      className="load-more"
                      onClick={loadMore}
                      disabled={recent.isFetchingNextPage}
                    >
                      {recent.isFetchingNextPage ? "Loading…" : "Load more"}
                    </button>
                  )}
                </nav>
              )}
            </Fragment>
          ))}
        </div>
      </aside>
      {menu &&
        createPortal(
          <div
            className="conversation-menu"
            ref={menuElement}
            role="menu"
            aria-label="Conversation actions"
            style={{ left: menu.left, top: menu.top }}
          >
            <button
              role="menuitem"
              disabled={change.isPending}
              onClick={() => prompt("rename")}
            >
              Rename conversation
            </button>
            <button
              role="menuitem"
              disabled={change.isPending}
              onClick={() =>
                change.mutate({
                  project: menu.project,
                  action: section === "archived" ? "restore" : "archive",
                })
              }
            >
              {section === "archived"
                ? "Restore conversation"
                : "Archive conversation"}
            </button>
            <button
              role="menuitem"
              className="danger"
              disabled={change.isPending}
              onClick={() => prompt("delete")}
            >
              Delete conversation
            </button>
          </div>,
          document.body,
        )}
      {dialog &&
        createPortal(
          <div className="modal-backdrop" onClick={() => setDialog(null)}>
            <section
              className="modal conversation-dialog"
              role="dialog"
              aria-modal="true"
              aria-labelledby="conversation-dialog-title"
              onClick={(event) => event.stopPropagation()}
            >
              <h2 id="conversation-dialog-title">
                {dialog.action === "rename"
                  ? "Rename conversation"
                  : "Delete conversation"}
              </h2>
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  change.mutate({ ...dialog, title });
                }}
              >
                {dialog.action === "rename" ? (
                  <label>
                    Conversation title
                    <input
                      aria-label="Conversation title"
                      autoFocus
                      maxLength={160}
                      value={title}
                      onChange={(event) => setTitle(event.target.value)}
                    />
                  </label>
                ) : (
                  <p>
                    Remove “{dialog.project.title}” from this workspace? Saved
                    design files stay on disk.
                  </p>
                )}
                {error && (
                  <p className="error" role="alert">
                    {error.message}
                  </p>
                )}
                <div className="conversation-dialog-actions">
                  <button type="button" onClick={() => setDialog(null)}>
                    Cancel
                  </button>
                  <button
                    className={
                      dialog.action === "delete" ? "danger" : "primary"
                    }
                    disabled={
                      change.isPending ||
                      (dialog.action === "rename" && !title.trim())
                    }
                  >
                    {change.isPending
                      ? "Saving…"
                      : dialog.action === "rename"
                        ? "Rename"
                        : "Delete"}
                  </button>
                </div>
              </form>
            </section>
          </div>,
          document.body,
        )}
    </>
  );
}
