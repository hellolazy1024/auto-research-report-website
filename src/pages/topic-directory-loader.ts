let directory: Promise<typeof import("./TopicDirectoryRoute")> | undefined;

export function loadTopicDirectory() {
  if (!directory) {
    directory = import("./TopicDirectoryRoute").catch(error => {
      directory = undefined;
      throw error;
    });
  }
  return directory;
}

// Only preload on navigation intent, not during the homepage critical path.
export function preloadTopicDirectory() {
  void loadTopicDirectory().catch(() => { /* Navigation can retry a failed preload. */ });
}
