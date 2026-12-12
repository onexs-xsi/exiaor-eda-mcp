export type Release = {
  version: string;
  sha256: string;
  bytes: number;
  updater_protocol: number;
  min_shell_version: string;
  code: string;
};

export type UpdateInfo = {
  shell_version: string;
  runtime_hash: string;
  updater_protocol: number;
  update_state: string;
  update_error: string;
  failed_hash: string;
};

export type Bridge = {
  info(): UpdateInfo;
  ready(): void;
  update(release: Release): Promise<void>;
};

export type Runtime = {
  VERSION: string;
  activate(): void;
  deactivate(): void;
  prepareUninstall(): Promise<void>;
  configure(): void;
  status(): void;
  selfCheck(): Promise<void>;
  setBridge(bridge: Bridge): void;
  idle(): boolean;
};
