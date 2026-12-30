FROM nginxinc/nginx-unprivileged:alpine

COPY index.html /usr/share/nginx/html/index.html
COPY portal.html /usr/share/nginx/html/portal.html
COPY admin.html /usr/share/nginx/html/admin.html
COPY register.html /usr/share/nginx/html/register.html
COPY status.html /usr/share/nginx/html/status.html
COPY my.html /usr/share/nginx/html/my.html
COPY news.html /usr/share/nginx/html/news.html
COPY courses.html /usr/share/nginx/html/courses.html
COPY site.js /usr/share/nginx/html/site.js
COPY samples/members-import-example.xlsx /usr/share/nginx/html/samples/members-import-example.xlsx
COPY nginx/nginx.conf /etc/nginx/conf.d/default.conf

HEALTHCHECK --interval=30s --timeout=3s CMD wget -q --spider http://localhost:8080/ || exit 1
