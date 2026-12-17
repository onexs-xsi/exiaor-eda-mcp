export function readDocumentIdentity(host: unknown, readOnly: boolean, onProof?: () => void): Promise<{
  uuid: string;
  tabId: string;
  documentType: number;
  parentProjectUuid?: string;
  parentLibraryUuid?: string;
} | undefined>;
