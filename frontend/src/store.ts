import { create } from "zustand";
export const tabs = [
  "Graph",
  "Agent",
  "TaskSpec",
  "IR",
  "DSP Core",
  "Experiment",
  "Simulation",
  "Execution",
  "Generated GRC",
  "Generated Python",
  "Logs",
  "Artifacts",
] as const;
export type Tab = (typeof tabs)[number];
export const useWorkspace = create<{
  selected: string | null;
  tab: Tab;
  setSelected: (id: string | null) => void;
  setTab: (tab: Tab) => void;
}>((set) => ({
  selected: null,
  tab: "Graph",
  setSelected: (selected) => set({ selected }),
  setTab: (tab) => set({ tab }),
}));
