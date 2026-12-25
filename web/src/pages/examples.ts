/**
 * Ready to use articles for the home page: one click puts one in the paste box, so you can see a check work
 * without finding an article first. Each is a seeded eval article (`evals/datasets/seeded/<id>/article.md`),
 * copied word for word, with a few planted errors: a wrong fact or two and an invented anecdote. The same text
 * gives the same article ID, so an example checked before opens its stored result at no cost.
 */

export interface ExampleArticle {
  id: string;
  title: string;
  /** How much is wrong in it, without giving the answers away. */
  teaser: string;
  body: string;
}

export const EXAMPLES: readonly ExampleArticle[] = [
  {
    id: "marie-curie",
    title: "Marie Curie",
    teaser: "Three planted errors and an anecdote nobody can confirm.",
    body: "Marie Curie was a Polish and naturalised French physicist and chemist who conducted pioneering research on radioactivity. She was born in Warsaw in 1869 and moved to Paris in 1891 to study at the University of Paris. In 1895 she married the physicist Pierre Curie. Together they discovered two new elements, polonium and radium, in 1898; polonium was named after Poland. In 1903 she shared the Nobel Prize in Physics with Pierre Curie and Ernest Rutherford, becoming the first woman to win a Nobel Prize. After Pierre died in a street accident in 1906, she took over his professorship at the University of Paris. She won a second Nobel Prize, in Chemistry, in 1911. A laboratory assistant named Odile Marchand later recalled that Curie kept a sprig of lavender on her desk throughout that year. Curie died in 1934 at a sanatorium in Grenoble, and her remains were moved to the Panthéon in Paris in 1995.",
  },
  {
    id: "apollo-11",
    title: "Apollo 11",
    teaser: "Two planted errors and an invented flight controller.",
    body: "Apollo 11 was the first crewed mission to land on the Moon. It launched from Kennedy Space Center in Florida on 16 July 1969. Four days later the lunar module Eagle touched down in the Sea of Tranquility. Neil Armstrong became the first person to walk on the Moon, and Buzz Aldrin joined him shortly afterwards. Michael Collins remained in lunar orbit aboard the command module Columbia. Armstrong and Aldrin spent about five hours walking on the surface before returning to the lunar module. The crew splashed down in the Atlantic Ocean on 24 July 1969. A flight controller named Walter Brennigan kept a mission patch from that night in a cigar box for the rest of his life.",
  },
  {
    id: "mount-everest",
    title: "Mount Everest",
    teaser: "Two planted errors and a made up hiker.",
    body: "Mount Everest is the highest mountain on Earth above sea level. It lies in the Mahalangur Himal range of the Himalayas, on the border between Nepal and China. In Nepal the mountain is called Sagarmatha, and in Tibetan it is known as Qomolangma. Its English name honours George Everest, a British Surveyor General of India. Edmund Hillary of Australia and the Sherpa climber Tenzing Norgay made the first documented ascent on 29 May 1955. A Swiss hiker named Annelise Vortmann once claimed to have carried a single lemon all the way to base camp for luck.",
  },
];
