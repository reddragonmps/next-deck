import type { ReactNode } from "react";

function Icon({ path, size = 20, className = "armada-icon" }: { path: ReactNode; size?: number; className?: string }) {
  return (
    <svg
      className={className}
      aria-hidden="true"
      focusable="false"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {path}
    </svg>
  );
}

const TAB_ICON_SIZE = 18;

export const tabIcons = {
  // "refresh-cw" icon from Lucide (https://lucide.dev), ISC License.
  Sync: (
    <Icon size={TAB_ICON_SIZE} path={<>
      <path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" />
      <path d="M21 3v5h-5" />
      <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" />
      <path d="M8 16H3v5" />
    </>} />
  ),
  // "folder" icon from Lucide (https://lucide.dev), ISC License.
  Folders: (
    <Icon size={TAB_ICON_SIZE} path={<>
      <path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />
    </>} />
  ),
  // "server" icon from Lucide (https://lucide.dev), ISC License.
  Server: (
    <Icon size={TAB_ICON_SIZE} path={<>
      <rect width="20" height="8" x="2" y="2" rx="2" ry="2" />
      <rect width="20" height="8" x="2" y="14" rx="2" ry="2" />
      <line x1="6" x2="6.01" y1="6" y2="6" />
      <line x1="6" x2="6.01" y1="18" y2="18" />
    </>} />
  ),
  Config: (
    <Icon size={TAB_ICON_SIZE} path={<>
      <path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915" />
      <circle cx="12" cy="12" r="3" />
    </>} />
  ),
};

export const uiIcons = {
  // "cloud" icon from Lucide (https://lucide.dev), ISC License.
  Cloud: <Icon path={<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z" />} />,
  // "folder" icon from Lucide (https://lucide.dev), ISC License.
  Folder: <Icon path={<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />} />,
  // "folder-open" icon from Lucide (https://lucide.dev), ISC License.
  FolderOpen: <Icon path={<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2" />} />,
  // "arrow-up" icon from Lucide (https://lucide.dev), ISC License.
  ArrowUp: <Icon path={<><path d="M12 19V5" /><path d="m5 12 7-7 7 7" /></>} />,
  // "plus" icon from Lucide (https://lucide.dev), ISC License.
  Plus: <Icon path={<><path d="M5 12h14" /><path d="M12 5v14" /></>} />,
  // "trash-2" icon from Lucide (https://lucide.dev), ISC License.
  Trash: <Icon path={<><path d="M3 6h18" /><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" /><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" /><path d="M10 11v6" /><path d="M14 11v6" /></>} />,
};

export const pluginIcon = uiIcons.Cloud;
