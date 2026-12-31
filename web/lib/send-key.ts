/** A key stands for one thing sent: pressed again it makes nothing twice, and anything else gets a key of its own. */
export const newKey = () => `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
