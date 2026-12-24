# Security

## Report a problem

Open a private report with **Security > Report a vulnerability** on the GitHub page of this repository. Please do not
open a public issue. Do not put a real token or real data into the report.

This works only after the owner of the repository has turned it on. Until then, people with access to the repository
contact the owner directly.

A problem of the server or of a database file belongs to
[LobsterDB](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/SECURITY.md).

## Supported versions

There is no release yet. Only the newest commit of the branch `main` gets corrections.

## What the client does

- It sends the token only in the header `Authorization`, only to the server of its address, and follows no redirect.
- Plain `http` works only on the same computer. For `https`, it always checks the certificate and the name.
- Values go to the server apart from the text of the query. The client has no function that builds the text of a query
  from values.
- It limits the time of a call, and the size, the depth and the number of values of an answer.
- It uses an answer only when it has the random value of its request, and refuses an answer to another request.
- It sends each write one time. With the option `write_keys`, it can send a write again after a lost answer, with the
  same random key, and the server saves it one time. No error and no log shows the key.
- The text of an error has no token, no address and no data.

## What it does not protect

- A program in the same process, such as a debugger or a monitoring tool, can read the token.
- Your own variables, files and logs. The [guide](docs/guide.md#what-a-log-or-another-tool-can-see) says what a log can
  show.
- The data on the server. The [document of
  LobsterDB](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/SECURITY.md#what-lobsterdb-does-not-protect) says
  what the database does not protect.
