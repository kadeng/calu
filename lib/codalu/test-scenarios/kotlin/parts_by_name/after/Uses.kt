package app

import people.Firm
import people.Person
import people.build as make

fun renamed(person: Person): Int {
    (val name, val address = mail) = person
    return address.send()
}

fun sameName(person: Person): Int {
    (val mail) = person
    return mail.send()
}

fun unused(person: Person) {
    (val _ = mail) = person
}

fun literal(people: List<Person>) = people.forEach { (val address = mail) -> address.send() }

fun loop(people: List<Person>) {
    for ((val address = mail) in people) address.send()
}

fun otherClass(firm: Firm): Int {
    (val address = mail) = firm
    return address.send()
}

fun byPlace(person: Person): Int {
    [val mail] = person
    return mail.send()
}

fun classOfResult(person: Person) = person.load(make())::class

fun classOfPart(person: Person) = person.load(make()).mail::class

fun classOfProperty(person: Person) = person.mail::class

fun Person.classOfOwn() = this.mail::class

fun classByName() = people.Person::class
