package parser

import (
	"encoding/json"
	"strings"

	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
)

var xhttpCamelToSnake = map[string]string{
	"xPaddingBytes":        "x_padding_bytes",
	"x-padding-bytes":      "x_padding_bytes",
	"noGRPCHeader":         "no_grpc_header",
	"no-grpc-header":       "no_grpc_header",
	"noSSEHeader":          "no_sse_header",
	"no-sse-header":        "no_sse_header",
	"scMaxEachPostBytes":   "sc_max_each_post_bytes",
	"scMinPostsIntervalMs": "sc_min_posts_interval_ms",
	"scMaxBufferedPosts":   "sc_max_buffered_posts",
	"scMaxConcurrentPosts": "sc_max_concurrent_posts",
	"scStreamUpServerSecs": "sc_stream_up_server_secs",
	"serverMaxHeaderBytes": "server_max_header_bytes",
	"xPaddingObfsMode":     "x_padding_obfs_mode",
	"xPaddingKey":          "x_padding_key",
	"xPaddingHeader":       "x_padding_header",
	"xPaddingPlacement":    "x_padding_placement",
	"xPaddingMethod":       "x_padding_method",
	"uplinkHTTPMethod":     "uplink_http_method",
	"sessionIDPlacement":   "session_placement",
	"sessionPlacement":     "session_placement",
	"sessionIDKey":         "session_key",
	"sessionKey":           "session_key",
	"sessionIDTable":       "session_table",
	"sessionTable":         "session_table",
	"sessionIDLength":      "session_length",
	"sessionLength":        "session_length",
	"seqPlacement":         "seq_placement",
	"seqKey":               "seq_key",
	"uplinkDataPlacement":  "uplink_data_placement",
	"uplinkDataKey":        "uplink_data_key",
	"uplinkChunkSize":      "uplink_chunk_size",
}

var xhttpXmuxCamelToSnake = map[string]string{
	"maxConcurrency":   "max_concurrency",
	"maxConnections":   "max_connections",
	"cMaxReuseTimes":   "c_max_reuse_times",
	"hMaxRequestTimes": "h_max_request_times",
	"hMaxReusableSecs": "h_max_reusable_secs",
	"hKeepAlivePeriod": "h_keep_alive_period",
}

func normalizeXhttpMapKeys(src map[string]any, keyMap map[string]string) map[string]any {
	out := make(map[string]any, len(src))
	for k, v := range src {
		targetKey := k
		if mapped, ok := keyMap[k]; ok {
			targetKey = mapped
		}
		if targetKey == "xmux" {
			if sub, ok := v.(map[string]any); ok {
				out[targetKey] = normalizeXhttpMapKeys(sub, xhttpXmuxCamelToSnake)
				continue
			}
		}
		if targetKey == "headers" {
			if sub, ok := v.(map[string]any); ok {
				normHeaders := make(map[string]any, len(sub))
				for hk, hv := range sub {
					switch val := hv.(type) {
					case string:
						normHeaders[hk] = []string{val}
					default:
						normHeaders[hk] = val
					}
				}
				out[targetKey] = normHeaders
				continue
			}
		}
		out[targetKey] = v
	}
	return out
}

func mergeXhttpRawMap(opts *option.V2RayXHTTPOptions, raw map[string]any) {
	if len(raw) == 0 {
		return
	}
	normalized := normalizeXhttpMapKeys(raw, xhttpCamelToSnake)
	if data, err := json.Marshal(normalized); err == nil {
		_ = json.Unmarshal(data, opts)
	}
}

func v2rayTransportXhttp(proxy map[string]string) option.V2RayXHTTPOptions {
	var opts option.V2RayXHTTPOptions
	if host, ok := proxy["host"]; ok && host != "" {
		opts.Host = host
	}
	if path, ok := proxy["path"]; ok && path != "" {
		opts.Path = path
	}
	if mode, ok := proxy["mode"]; ok && mode != "" {
		opts.Mode = mode
	}
	if padding := firstNonEmpty(proxy["x_padding_bytes"], proxy["x-padding-bytes"], proxy["xPaddingBytes"]); padding != "" {
		opts.XPaddingBytes = option.V2RayXHTTPRange(padding)
	}
	noGrpc := firstNonEmpty(proxy["no_grpc_header"], proxy["no-grpc-header"], proxy["noGRPCHeader"])
	if strings.EqualFold(noGrpc, "true") || noGrpc == "1" {
		opts.NoGRPCHeader = true
	}
	if extra, ok := proxy["extra"]; ok && strings.TrimSpace(extra) != "" {
		var raw map[string]any
		if err := json.Unmarshal([]byte(extra), &raw); err == nil {
			mergeXhttpRawMap(&opts, raw)
		}
	}
	return opts
}

func clashTransportXhttp(rawOpts map[string]any) *option.V2RayTransportOptions {
	var opts option.V2RayXHTTPOptions
	if len(rawOpts) > 0 {
		if extraVal, ok := rawOpts["extra"]; ok {
			switch v := extraVal.(type) {
			case map[string]any:
				mergeXhttpRawMap(&opts, v)
			case string:
				if strings.TrimSpace(v) != "" {
					var extraMap map[string]any
					if err := json.Unmarshal([]byte(v), &extraMap); err == nil {
						mergeXhttpRawMap(&opts, extraMap)
					}
				}
			}
		}
		// Copy non-extra fields on top so explicit top-level keys take precedence.
		top := make(map[string]any, len(rawOpts))
		for k, v := range rawOpts {
			if k != "extra" {
				top[k] = v
			}
		}
		mergeXhttpRawMap(&opts, top)
	}
	return &option.V2RayTransportOptions{
		Type:         C.V2RayTransportTypeXHTTP,
		XHTTPOptions: opts,
	}
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}
