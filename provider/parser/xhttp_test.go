package parser

import (
	"context"
	"testing"

	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
	"github.com/stretchr/testify/require"
)

func TestParseVlessXhttpSubscriptionLink(t *testing.T) {
	link := "vless://f6781d18-9e64-4d14-9b8a-ba2fefcd0d5b@cf.877771.xyz:443?packetEncoding=xudp&type=xhttp&mode=stream-one&alpn=h3&extra=%7B%22xPaddingObfsMode%22%3Atrue%2C%22xPaddingMethod%22%3A%22tokenish%22%2C%22xPaddingPlacement%22%3A%22queryInHeader%22%2C%22xPaddingHeader%22%3A%22CqBCRk%22%2C%22xPaddingKey%22%3A%22_CqBCRk%22%7D&host=xh.zuohl.top&sni=xh.zuohl.top&path=%2F%3Fproxyip%3Dproxyip.zuohl.top%26ed%3D2560&encryption=none&ech=lido.fi%2Bhttps%3A%2F%2F223.5.5.5%2Fdns-query&security=tls#cf.877771.xyz"

	outbound, err := ParseSubscriptionLink(link)
	require.NoError(t, err)
	require.Equal(t, C.TypeVLESS, outbound.Type)

	opts, ok := outbound.Options.(*option.VLESSOutboundOptions)
	require.True(t, ok)
	require.NotNil(t, opts.Transport)
	require.Equal(t, C.V2RayTransportTypeXHTTP, opts.Transport.Type)

	xhttp := opts.Transport.XHTTPOptions
	require.Equal(t, "xh.zuohl.top", xhttp.Host)
	require.Equal(t, "/?proxyip=proxyip.zuohl.top&ed=2560", xhttp.Path)
	require.Equal(t, "stream-one", xhttp.Mode)
	require.True(t, xhttp.XPaddingObfsMode)
	require.Equal(t, "tokenish", xhttp.XPaddingMethod)
	require.Equal(t, "queryInHeader", xhttp.XPaddingPlacement)
	require.Equal(t, "CqBCRk", xhttp.XPaddingHeader)
	require.Equal(t, "_CqBCRk", xhttp.XPaddingKey)

	require.NotNil(t, opts.TLS)
	require.True(t, opts.TLS.Enabled)
	require.Equal(t, []string{"h3"}, []string(opts.TLS.ALPN))
	require.Nil(t, opts.TLS.UTLS)
	require.NotNil(t, opts.TLS.ECH)
	require.True(t, opts.TLS.ECH.Enabled)
	require.Equal(t, "lido.fi", opts.TLS.ECH.QueryServerName)
}

func TestParseClashVlessXhttp(t *testing.T) {
	yamlContent := `
proxies:
  - name: test-xhttp
    type: vless
    server: example.com
    port: 443
    uuid: 11111111-1111-1111-1111-111111111111
    tls: true
    servername: example.com
    network: xhttp
    xhttp-opts:
      host: xh.example.com
      path: /xhttp
      mode: stream-up
      no-grpc-header: true
      x-padding-bytes: 100-500
      extra:
        xPaddingObfsMode: true
        xPaddingMethod: tokenish
`
	outbounds, _, err := ParseClashSubscription(context.Background(), yamlContent)
	require.NoError(t, err)
	require.Len(t, outbounds, 1)

	opts, ok := outbounds[0].Options.(*option.VLESSOutboundOptions)
	require.True(t, ok)
	require.NotNil(t, opts.Transport)
	require.Equal(t, C.V2RayTransportTypeXHTTP, opts.Transport.Type)

	xhttp := opts.Transport.XHTTPOptions
	require.Equal(t, "xh.example.com", xhttp.Host)
	require.Equal(t, "/xhttp", xhttp.Path)
	require.Equal(t, "stream-up", xhttp.Mode)
	require.True(t, xhttp.NoGRPCHeader)
	require.Equal(t, option.V2RayXHTTPRange("100-500"), xhttp.XPaddingBytes)
	require.True(t, xhttp.XPaddingObfsMode)
	require.Equal(t, "tokenish", xhttp.XPaddingMethod)
}
