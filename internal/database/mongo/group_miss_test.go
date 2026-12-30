package mongo

import "testing"

func TestImportID(t *testing.T) {
	a := RequestTitle{Title: "example", Year: "2026"}
	for _, b := range []RequestTitle{{Title: "example"}, {Title: "example", Year: "2026", Audio: "kor"}, {Title: "example 2026"}} {
		if importID(a) == importID(b) {
			t.Fatal(b)
		}
	}
}
