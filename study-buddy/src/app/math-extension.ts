import { MarkedExtension, Tokens } from 'marked';

// Keeps LaTeX intact through markdown parsing. ngx-markdown runs marked
// first, then KaTeX over the resulting DOM.

interface MathToken extends Tokens.Generic {
    type: 'mathBlock' | 'mathInline';
    raw: string;
    text: string;
    literal?: boolean; // A dollar sign that isn't maths, such as a price
}

// Stops markup characters inside a formula becoming HTML
function escapeHtml(value: string): string {
    return value
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

const mathBlock = {
    name: 'mathBlock',
    level: 'block' as const,
    start(src: string) {
        return src.search(/\$\$|\\\[/);
    },
    tokenizer(src: string): MathToken | undefined {
        const match = /^\$\$([\s\S]+?)\$\$/.exec(src) ?? /^\\\[([\s\S]+?)\\\]/.exec(src);
        if (!match) {
            return undefined;
        }
        return { type: 'mathBlock', raw: match[0], text: match[1] };
    },
    renderer(token: MathToken) {
        return `<p>$$${escapeHtml(token.text)}$$</p>\n`;
    },
};

const mathInline = {
    name: 'mathInline',
    level: 'inline' as const,
    start(src: string) {
        return src.search(/\\?\$|\\[([]/);
    },
    tokenizer(src: string): MathToken | undefined {
        // Display maths in the middle of a line, a list or a table
        const display = /^\$\$([\s\S]+?)\$\$/.exec(src) ?? /^\\\[([\s\S]+?)\\\]/.exec(src);
        if (display) {
            return { type: 'mathInline', raw: display[0], text: `$${display[1]}$` };
        }
        const brackets = /^\\\(([\s\S]+?)\\\)/.exec(src);
        if (brackets) {
            return { type: 'mathInline', raw: brackets[0], text: brackets[1] };
        }
        // No space just inside either $ and no digit after, so "$5 and $10" stays as prices
        const match = /^\$(?![\s$])((?:[^$\\]|\\.)+?)\$(?!\d)/.exec(src);
        if (match && !/\s$/.test(match[1])) {
            return { type: 'mathInline', raw: match[0], text: match[1] };
        }
        const dollar = /^\\?\$/.exec(src);
        return dollar ? { type: 'mathInline', raw: dollar[0], text: '', literal: true } : undefined;
    },
    renderer(token: MathToken) {
        // KaTeX looks for pairs of $ within one element, so a lone one gets its own
        return token.literal ? '<span>$</span>' : `$${escapeHtml(token.text)}$`;
    },
};

export const MATH_EXTENSION: MarkedExtension = {
    extensions: [mathBlock, mathInline],
};
