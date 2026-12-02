// One chat pane per root folder (requirement 85): the pure decisions of `shared/folderTabs.ts`.
import { describe, expect, it } from 'vitest';
import {
  MAX_PANES,
  folderChanges,
  folderTabs,
  followEditor,
  frontAfterChange,
  newlyWaiting,
  paneFolders,
  stripShown,
  type FolderRef,
} from '../../src/shared/folderTabs';

/**
 * Make a local root folder.
 *
 * @param name The folder's name.
 * @returns The folder with a `file:` URI.
 */
function folder(name: string): FolderRef {
  return { uri: `file:///work/${name}`, name };
}

const A = folder('a');
const B = folder('b');
const C = folder('c');

describe('paneFolders', () => {
  it('gives a pane to local folders only, in workspace order', () => {
    const remote = { uri: 'vscode-vfs://github/x', name: 'x' };
    expect(paneFolders([remote, A, B])).toEqual({ panes: [A, B], dropped: [] });
  });

  it('caps the panes at eight and names the folders beyond the cap', () => {
    const folders = Array.from({ length: 10 }, (_, i) => folder(`f${i}`));
    const { panes, dropped } = paneFolders(folders);
    expect(MAX_PANES).toBe(8);
    expect(panes).toEqual(folders.slice(0, 8));
    expect(dropped).toEqual(folders.slice(8));
  });
});

describe('folderChanges', () => {
  it('starts the panes of added folders and stops those of removed ones, keeping the others', () => {
    expect(folderChanges([A.uri, B.uri], [B, C])).toEqual({ start: [C], stop: [A.uri] });
  });

  it('changes nothing when the folders are the same', () => {
    expect(folderChanges([A.uri, B.uri], [A, B])).toEqual({ start: [], stop: [] });
  });
});

describe('frontAfterChange', () => {
  it('keeps the pane in front and its pin while its folder stays', () => {
    const state = { front: B.uri, pinned: true };
    expect(frontAfterChange(state, [A, B])).toBe(state);
  });

  it('brings the first pane to the front and drops the pin when the front folder was removed', () => {
    expect(frontAfterChange({ front: B.uri, pinned: true }, [A, C])).toEqual({ front: A.uri, pinned: false });
  });

  it('has no pane in front without folders', () => {
    expect(frontAfterChange({ front: A.uri, pinned: false }, [])).toEqual({ front: undefined, pinned: false });
  });
});

describe('followEditor', () => {
  const base = { state: { front: A.uri, pinned: false }, panes: [A, B], paneVisible: true };

  it("brings the pane of the editor's folder to the front", () => {
    expect(followEditor({ ...base, editorFolder: B.uri })).toBe(B.uri);
  });

  it('never opens or changes the side bar while no calu pane is visible there', () => {
    expect(followEditor({ ...base, paneVisible: false, editorFolder: B.uri })).toBeUndefined();
  });

  it('keeps a pinned pane in front', () => {
    expect(followEditor({ ...base, state: { front: A.uri, pinned: true }, editorFolder: B.uri })).toBeUndefined();
  });

  it('keeps the pane in front for no editor, a file outside the panes, or the same folder', () => {
    expect(followEditor({ ...base, editorFolder: undefined })).toBeUndefined();
    expect(followEditor({ ...base, editorFolder: C.uri })).toBeUndefined();
    expect(followEditor({ ...base, editorFolder: A.uri })).toBeUndefined();
  });
});

describe('folderTabs', () => {
  it('shows no strip with one folder or none', () => {
    expect(stripShown(0)).toBe(false);
    expect(stripShown(1)).toBe(false);
    expect(stripShown(2)).toBe(true);
    expect(folderTabs([A], A.uri, { [A.uri]: 2 })).toEqual([]);
  });

  it("marks the pane's own tab and says in the label when a folder's session needs the user", () => {
    expect(folderTabs([A, B], B.uri, { [A.uri]: 2 })).toEqual([
      { uri: A.uri, name: 'a', own: false, waiting: 2, label: 'a, needs you (2 waiting)' },
      { uri: B.uri, name: 'b', own: true, waiting: 0, label: 'b' },
    ]);
  });
});

describe('newlyWaiting', () => {
  it('names only the folders that went from no waiting decision to some', () => {
    expect(newlyWaiting({ [A.uri]: 1, [B.uri]: 0 }, { [A.uri]: 2, [B.uri]: 1, [C.uri]: 0 })).toEqual([B.uri]);
  });
});
