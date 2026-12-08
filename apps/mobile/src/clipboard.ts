import * as Clipboard from 'expo-clipboard';

/**
 * Copies ``text`` to the clipboard on the web and on native (#261). Returns
 * whether it worked; callers fall back to "select the text" when it didn't.
 */
export async function copyText(text: string): Promise<boolean> {
  try {
    return await Clipboard.setStringAsync(text);
  } catch {
    return false;
  }
}
