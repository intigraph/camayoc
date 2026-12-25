# Commands from a pendant

A pendant can bring its own commands. None of them runs until a person approves it in the store that uses it.

**1. Declare a command.** It is a few facts. In a camayoc checkout, with Quipu newer than 0.19.27:

```bash
body='{"query":"SELECT ?person WHERE { ?person <http://example.org/name> $name }"}'
sha=$(printf '{"sparql":%s}' "$body" | sha256sum | cut -d' ' -f1)  # a wrong hash is refused later
cat > people.ttl <<END
@prefix q: <https://scbrown.github.io/quechua/ns#> . @prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix ex: <http://example.org/> .
<urn:camayoc:command:people.find> a q:Command ; q:commandName "people.find" ; q:reach "read" ;
  <http://www.w3.org/2000/01/rdf-schema#comment> "Find people by name" ;
  q:competencyQuestion "Who has this name?" ; q:runsVia "quipu" ; q:parameterShape ex:Find .
ex:Find a sh:NodeShape ; sh:property ex:Find-name .
ex:Find-name sh:path ex:name ; sh:name "name" ; sh:minCount 1 ; sh:maxCount 1 ;
  sh:datatype <http://www.w3.org/2001/XMLSchema#string> .
<urn:camayoc:recipe:people.find:$sha> a q:Recipe ; q:implementsCommand <urn:camayoc:command:people.find> ;
  q:reach "read" ; q:bodyKind "sparql" ; q:recipeBody '$body' ; q:recipeSha256 "$sha" ;
  <http://www.w3.org/ns/prov#wasDerivedFrom> ex:people-pendant .
END
qp shapes load capability vendor/quechua/capability.shapes.ttl --db people.db
qp shapes load recipes camayoc_cli/data/recipes.shapes.ttl --db people.db
qp knot people.ttl --db people.db
qp share --output people-pendant --destination internal --db people.db
```

**2. Approve it.** In your own store, here `store.db` behind `QUIPU_SERVER`, with
[Quipu's governance shapes](https://github.com/intigraph/quipu/blob/main/shapes/governance.ttl) loaded.
The last line is the approval: it shows the query and asks once.

```bash
qp shapes load people people-pendant/shapes.ttl --db store.db
qp import people-pendant --db store.db
qp import promote "$(jq -r .share_id people-pendant/manifest.json)" --into urn:camayoc:interfaces:people --db store.db
cy commands approve people
```

**3. Run it.** Running is still switched off in this build: until then `cy` refuses and says so, and step 4 lists no tool.

```bash
cy people find --name Bob
```

**4. Use it as an MCP tool.** Add `{"command": "cy", "args": ["mcp"]}` to your MCP client. The tool is `people_find`.

**5. Take the approval back.** `cy commands revoke people`. More: [design](design/pendant-commands.md).
