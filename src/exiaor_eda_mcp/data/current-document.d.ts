export type DocumentInventory = {partial: boolean; project: unknown; tree: unknown};
export function readDocumentIdentity(host: unknown, readOnly: boolean, onProof?: (inventory: DocumentInventory) => void): Promise<{
  uuid: string;
  tabId: string;
  documentType: number;
  parentProjectUuid?: string;
  parentLibraryUuid?: string;
} | undefined>;
