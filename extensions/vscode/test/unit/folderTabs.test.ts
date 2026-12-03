// One chat pane per root folder (requirement 85): the pure decisions of `shared/folderTabs.ts`.
import { describe, expect, it } from 'vitest';
import {
  MAX_PANES,
  folderChanges,
  followEditor,
  frontAfterChange,
  newlyWaiting,
  paneFolders,
  paneTabs,
  stripShown,
  tabNames,
  type FolderRef,
} from '../../src/shared/folderTabs';

/**
 * Make a local root folder.
 *
 * @param name The folder's name.
 * @param parent The directory that holds it.
 * @returns The folder with a `file:` URI.
 */
function folder(name: string, parent = 'work'): FolderRef {
  return { uri: `file:///${parent}/${name}`, name, path: `/${parent}/${name}` };
}

const A = folder('a');
const B = folder('b');
const C = folder('c');

describe('paneFolders', () => {
  it('gives a pane to local folders only, in workspace order', () => {
    const remote = { uri: 'vscode-vfs://github/x', name: 'x', path: '/x' };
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
  it('keeps the pane in view and its pin while its folder stays', () => {
    const state = { front: B.uri, pinned: true };
    expect(frontAfterChange(state, [A.uri, B.uri])).toBe(state);
  });

  it('brings the first pane into view and drops the pin when the folder in view was removed', () => {
    expect(frontAfterChange({ front: B.uri, pinned: true }, [A.uri, C.uri])).toEqual({ front: A.uri, pinned: false });
  });

  it('has no pane in view without folders', () => {
    expect(frontAfterChange({ front: A.uri, pinned: false }, [])).toEqual({ front: undefined, pinned: false });
  });
});

describe('followEditor', () => {
  const base = { state: { front: A.uri, pinned: false }, panes: [A.uri, B.uri], lastEditorFolder: A.uri };

  it("brings the pane of the editor's folder into view when the editor moves to that folder", () => {
    expect(followEditor({ ...base, editorFolder: B.uri })).toBe(B.uri);
  });

  it('keeps a pinned pane in view', () => {
    expect(followEditor({ ...base, state: { front: A.uri, pinned: true }, editorFolder: B.uri })).toBeUndefined();
  });

  it('keeps the pane in view for no editor, a file outside the panes, or the folder in view', () => {
    expect(followEditor({ ...base, editorFolder: undefined })).toBeUndefined();
    expect(followEditor({ ...base, editorFolder: C.uri })).toBeUndefined();
    expect(followEditor({ ...base, lastEditorFolder: B.uri, editorFolder: A.uri })).toBeUndefined();
  });

  it('keeps a pane chosen with a tab while the editor stays in its folder', () => {
    // The user clicked the tab of B while the editor shows a file of A; another file of A opens.
    expect(followEditor({ ...base, state: { front: B.uri, pinned: false }, editorFolder: A.uri, lastEditorFolder: A.uri })).toBeUndefined();
    // The first file of a pane's folder in the window brings that pane into view.
    expect(followEditor({ ...base, state: { front: B.uri, pinned: false }, editorFolder: A.uri, lastEditorFolder: undefined })).toBe(A.uri);
  });
});

describe('tabNames', () => {
  it("uses the folder's name, and adds the parent's name when two folders have the same name", () => {
    expect(tabNames([folder('app', 'client'), folder('app', 'server'), folder('docs')])).toEqual(['client/app', 'server/app', 'docs']);
  });

  it('reads Windows paths too', () => {
    const win = (parent: string): FolderRef => ({ uri: `file:///c%3A/${parent}/app`, name: 'app', path: `c:\\${parent}\\app` });
    expect(tabNames([win('one'), win('two')])).toEqual(['one/app', 'two/app']);
  });
});

describe('paneTabs', () => {
  it('shows no strip with one folder or none', () => {
    expect(stripShown(0)).toBe(false);
    expect(stripShown(1)).toBe(false);
    expect(stripShown(2)).toBe(true);
  });

  it("marks the tab of the pane in view and says in the label when a folder's session needs the user", () => {
    expect(paneTabs([A, B], B.uri, { [A.uri]: 2 })).toEqual([
      { uri: A.uri, text: 'a', path: '/work/a', inView: false, waiting: 2, label: 'a, needs you (2 waiting)' },
      { uri: B.uri, text: 'b', path: '/work/b', inView: true, waiting: 0, label: 'b' },
    ]);
  });
});

describe('newlyWaiting', () => {
  it('names only the folders that went from no waiting decision to some', () => {
    expect(newlyWaiting({ [A.uri]: 1, [B.uri]: 0 }, { [A.uri]: 2, [B.uri]: 1, [C.uri]: 0 })).toEqual([B.uri]);
  });
});
