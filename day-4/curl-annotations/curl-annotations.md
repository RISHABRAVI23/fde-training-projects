All the annotations (answers) are next to the related lines in `Quotations`


* !!! WARNING !!!
* This is a debug build of libcurl, do not use in production.
* Host api.github.com:443 was resolved.
* IPv6: (none)
* IPv4: 20.207.73.85
*   Trying 20.207.73.85:443...
* schannel: SSL/TLS connection with api.github.com port 443 (step 1/3)
* schannel: checking server certificate revocation
* schannel: disabled automatic use of client certificate
* ALPN: curl offers http/1.1
* schannel: sending initial handshake data: sending 461 bytes.
* schannel: sent initial handshake data: sent 461 bytes
* schannel: SSL/TLS connection with api.github.com port 443 (step 2/3)
* schannel: failed to receive handshake, need more data
* schannel: SSL/TLS connection with api.github.com port 443 (step 2/3)
* schannel: sending next handshake data: sending 64 bytes.
* schannel: SSL/TLS handshake complete
* schannel: SSL/TLS connection with api.github.com port 443 (step 3/3)
* ALPN: server accepted http/1.1
* Established connection to api.github.com (20.207.73.85 port 443) from 192.1.130.7 port 11101 `IP 20.207.73.85, PORT 443 because http.`
* using HTTP/1.x
* sending last upload chunk of 91 bytes
* Curl_xfer_send(len=91, eos=1) -> 0, 91
> GET /users/octocat HTTP/1.1
> Host: api.github.com
> User-Agent: curl/8.23.0
> Accept: */*
> 
* Request completely sent off
* schannel: remote party requests renegotiation
* schannel: renegotiating SSL/TLS connection
* schannel: SSL/TLS connection with api.github.com port 443 (step 2/3)
* schannel: SSL/TLS handshake complete
* schannel: SSL/TLS connection with api.github.com port 443 (step 3/3)
* schannel: SSL/TLS connection renegotiated
* schannel: remote party requests renegotiation
* schannel: renegotiating SSL/TLS connection
* schannel: SSL/TLS connection with api.github.com port 443 (step 2/3)
* schannel: SSL/TLS handshake complete
* schannel: SSL/TLS connection with api.github.com port 443 (step 3/3) `My pc uses Schannel, Windows's built-in TLS library and that does not show/print the certficate version and other details.`

`Checked TLS certificate details using browser, issued to *.github.com, issued by: Sectigo Public Server Authentication CA DV E36`
* schannel: SSL/TLS connection renegotiated
< HTTP/1.1 200 OK `Headers added: date, content-type, cache-control, vary, etag, last-modified, x-github-media-type, access-control-expose-headers, access-control-allow-origin, etc.`
< Date: Sat, 28 Nov 2026 08:55:14 GMT
< Content-Type: application/json; charset=utf-8
< Cache-Control: public, max-age=60, s-maxage=60
< Vary: Accept,Accept-Encoding, Accept, X-Requested-With
< ETag: W/"5f345a22401e5e6c5a44bb7f77d69a99c023c51e12832ed3c31fe31e7bab6ef3" 
< Last-Modified: Sun, 22 Nov 2026 12:47:20 GMT
< X-GitHub-Media-Type: github.v3; format=json
< x-github-api-version-selected: 2022-11-28
< Access-Control-Expose-Headers: ETag, Link, Location, Retry-After, X-GitHub-OTP, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Used, X-RateLimit-Resource, X-RateLimit-Reset, X-OAuth-Scopes, X-Accepted-OAuth-Scopes, X-Poll-Interval, X-GitHub-Media-Type, X-GitHub-SSO, X-GitHub-Request-Id, Deprecation, Sunset, Warning
< Access-Control-Allow-Origin: *
* Parsed STS header fine (1 entries)
< Strict-Transport-Security: max-age=31536000; includeSubdomains; preload
< X-Frame-Options: deny
< X-Content-Type-Options: nosniff
< X-XSS-Protection: 0
< Referrer-Policy: origin-when-cross-origin, strict-origin-when-cross-origin
< Content-Security-Policy: default-src 'none'
< Server: github.com
< Accept-Ranges: bytes
`RateLimit Headers (by Github)`
< X-RateLimit-Limit: 60
< X-RateLimit-Remaining: 52
< X-RateLimit-Used: 8
< X-RateLimit-Resource: core
< X-RateLimit-Reset: 1795856152
< Content-Length: 1350
< X-GitHub-Request-Id: 2B5D:3A14AC:3692645:53FCBCB:6B0A96F2
< x-github-edge-region: centralindia
< 
{
  "login": "octocat",
  "id": 583231,
  "node_id": "MDQ6VXNlcjU4MzIzMQ==",
  "avatar_url": "https://avatars.githubusercontent.com/u/583231?v=4",
  "gravatar_id": "",
  "url": "https://api.github.com/users/octocat",
  "html_url": "https://github.com/octocat",
  "followers_url": "https://api.github.com/users/octocat/followers",
  "following_url": "https://api.github.com/users/octocat/following{/other_user}",
  "gists_url": "https://api.github.com/users/octocat/gists{/gist_id}",
  "starred_url": "https://api.github.com/users/octocat/starred{/owner}{/repo}",
  "subscriptions_url": "https://api.github.com/users/octocat/subscriptions",
  "organizations_url": "https://api.github.com/users/octocat/orgs",
  "repos_url": "https://api.github.com/users/octocat/repos",
  "events_url": "https://api.github.com/users/octocat/events{/privacy}",
  "received_events_url": "https://api.github.com/users/octocat/received_events",
  "type": "User",
  "user_view_type": "public",
  "site_admin": false,
  "name": "The Octocat",
  "company": "@github",
  "blog": "https://github.blog",
  "location": "San Francisco",
  "email": null,
  "hireable": null,
  "bio": null,
  "twitter_username": null,
  "public_repos": 8,
  "public_gists": 8,
  "followers": 25407,
  "following": 9,
  "created_at": "2011-01-25T18:44:36Z",
  "updated_at": "2026-11-22T12:47:20Z"
}
* Connection #0 to host api.github.com:443 left intact