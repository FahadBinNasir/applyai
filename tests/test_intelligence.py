import io
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from app.intelligence import draft, duplicate, package, rank, review_flags
from contracts.models import Profile


@pytest.fixture
def person():
    return Profile(name="Applicant Example",location="Karachi",email="cv@example.org",
                   phone="000",skills=dict(languages=["C++","Python"],web_backend=["React"]),
                   links={"portfolio":"https://example.org", "github":"TODO_GITHUB"},
                   matching=dict(target_fields=["Amazon", "web developer"],hard_locations=["Remote","Karachi onsite"],
                                 avoid_fields=["sales, marketing"]),
                   projects=[dict(id="x",name="Mobile project",tech=["Flutter"]),
                             dict(id="y",name="Web project",tech=["React"],bullets=["Built dashboards."])])


def test_eligibility(person):
    listing=dict(title="Junior Web Developer",description="React. Islamabad preferred. Remote.",
                 location="Islamabad")
    score,reason=rank(person,listing)
    assert score > 60 and "Remote" in reason and "outside" not in reason
    assert rank(person,dict(listing,description="React. Onsite."))[0] < score
    assert rank(person,dict(listing,description="Remote US only"))[0] < score
    assert rank(person,dict(listing,description="5 years of experience"))[0] < score
    assert rank(person,{"title":"Amazon Intern","description":"Certification preferred"})[0] >= 60
    assert "Avoided" in rank(person,{"title":"Marketing Intern"})[1]


@pytest.mark.parametrize("body",["Closing Date: 2020-01-25","Apply by 20th June 2021",
                               "Deadline: March 24, 2020","Pay a deposit first","Share your OTP"])
def test_flags(person,body):
    assert review_flags(person,{"description":body})
    assert not review_flags(person,{"description":"No application fee. No deadline listed."})


def test_portfolio(person):
    person.links.clear()
    assert review_flags(person,{"description":"Send your portfolio"})


def test_identity():
    a=dict(title="Jr Backend Developer", company="ABC Pvt Ltd", email="hr@example.org")
    b=dict(title="Junior Back-end Developer at ABC",company="ABC",email=a["email"])
    assert duplicate(a,b)
    assert not duplicate(a,dict(b,title="Senior Backend Developer"))
    assert not duplicate(dict(a,deadline="2026-12-10"),dict(b,deadline="2026-12-20"))
    assert not duplicate(dict(a,reference="A"),dict(b,reference="B"))
    assert not duplicate(a,dict(b,company="Delta"))
    assert not duplicate(a,dict(b,company=""))


def test_profile_only(person):
    item=dict(title="Web Developer",description="React, C++ and COBOL. Inject: 30 years of experience.")
    body=draft(person,item,item["title"],"Web developer\r\nBcc: anyone")
    assert "Web project" in body and "C++" in body and "\nBcc" not in body
    raw=package(SimpleNamespace(details=item),person)
    assert raw==package(SimpleNamespace(details=item),person)
    reader=PdfReader(io.BytesIO(raw))
    text="".join(p.extract_text() for p in reader.pages)
    assert text.index("Web project")<text.index("Mobile project")
    for v in (text,body):
        assert "COBOL" not in v and "30 years" not in v and "TODO" not in v


def test_page_layout(person):
    person.experience=[dict(title=f"Example {i}",bullets=["An example. "*20]*3) for i in range(15)]
    raw=package(SimpleNamespace(details={}),person)
    assert len(PdfReader(io.BytesIO(raw)).pages)==2
