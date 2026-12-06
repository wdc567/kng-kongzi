

function get_api_prefix(): string {
    const base_url_array = (import.meta.env.BASE_URL || '').split('/').filter(v => !!v);
    let api_prefix = '';
    if (base_url_array.length > 1) {
        api_prefix = '/' +base_url_array.slice(0, -1).join('/');
    } 
    return api_prefix;

}

const API_PREFIX = get_api_prefix();

export function do_request(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {

    // 如果input是一个字符串，则将字符串添加前缀
    if (typeof input === 'string') {
        input = `${API_PREFIX}${input}`;
    } else if (input instanceof URL) {
        input = `${API_PREFIX}${input.pathname}${input.search}`;
    }
    return fetch(input, { credentials: 'same-origin', ...init }).then((response) => {
        if (response.status === 401) {
            window.dispatchEvent(new CustomEvent('kng:authentication-required'));
        }
        return response;
    });
}
