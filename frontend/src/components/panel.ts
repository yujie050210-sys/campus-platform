import type { InjectionKey } from "vue";

export type PanelTab = "materials" | "sources" | "artifacts" | "diff" | "draft";

/** 壳层按需面板的最小控制面：会话页用它把「来源」送到右侧面板。 */
export interface FolioPanel {
  open: (tab: PanelTab) => void;
}

export const FOLIO_PANEL_KEY: InjectionKey<FolioPanel> = Symbol("folio-panel");
