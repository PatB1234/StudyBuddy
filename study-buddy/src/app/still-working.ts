// Shown under a loader every 20s, so a long wait doesn't look like a hang
export const STILL_WORKING_INTERVAL_MS = 20000;

const STILL_WORKING_MESSAGES = [
    'Still working on it. This is taking a bit longer than usual.',
    'Still going. When lots of people are studying at once, this can take a couple of minutes.',
    'Nearly there, thanks for waiting.',
    "Still working. Your request hasn't been lost.",
    "This is taking much longer than normal, but it's still being processed.",
];

// tick 1 is the first 20s mark; after the list, it loops from the second message on
export function stillWorkingMessage(tick: number): string {
    if (tick < 1) {
        return '';
    }
    const count = STILL_WORKING_MESSAGES.length;
    if (tick <= count) {
        return STILL_WORKING_MESSAGES[tick - 1];
    }
    return STILL_WORKING_MESSAGES[1 + (tick - count - 1) % (count - 1)];
}
